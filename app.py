"""比特幣量子風險哨兵 — API 伺服器。

啟動：python -m uvicorn app:app --port 8770
"""
import random
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core import agent, esplora, exposure, fees, market, patrol, quantum, scheduler

ROOT = Path(__file__).parent
MAX_ADDRESSES = 20  # 對公開 API 保持禮貌，一次最多查 20 個地址

@asynccontextmanager
async def lifespan(_app):
    scheduler.start()   # 自動定時巡檢的背景執行緒；上次開著的話會繼續巡檢
    yield


app = FastAPI(title="BTC Quantum Sentinel PoC", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


class WatchItem(BaseModel):
    address: str
    label: str = ""


class ScanIn(BaseModel):
    addresses: list[WatchItem] = Field(default_factory=list)
    network: str = "mainnet"
    demo: bool = False


class PlanEntry(BaseModel):
    address: str
    type: str
    utxo_count: int
    utxo_values: list[int] | None = None
    balance_sats: int


class PlanIn(BaseModel):
    entries: list[PlanEntry]
    network: str = "mainnet"
    dest_type: str = "p2wpkh"


class PatrolIn(BaseModel):
    watch: list[WatchItem] = Field(default_factory=list)
    safe: list[str] = Field(default_factory=list)
    network: str = "mainnet"
    demo: bool = False
    use_ai: bool = True
    ai_mode: str = "oneshot"   # oneshot：每次巡檢只呼叫 AI 1 次；agent：AI 自己選工具
    fresh: bool = False        # 示範模式不用快取，重新呼叫 AI


class ScheduleIn(BaseModel):
    watch: list[WatchItem] = Field(default_factory=list)
    safe: list[str] = Field(default_factory=list)
    network: str = "mainnet"
    demo: bool = False
    interval_min: int = 15
    ai: bool = True   # 有重要變化時才呼叫 AI，且每天有上限


def _check_network(n: str) -> None:
    if n not in esplora.BASES:
        raise HTTPException(400, f"不支援的網路：{n}")


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/api/status")
def status():
    return {"ai": agent.available(), "provider": agent.provider(), "model": agent.model_name(),
            "networks": list(esplora.BASES)}


@app.get("/api/market")
def get_market(network: str = "mainnet"):
    _check_network(network)
    return market.snapshot(network)


@app.post("/api/scan")
def scan(body: ScanIn):
    _check_network(body.network)
    if body.demo:
        results, _ = patrol.demo_results()
        m = market.snapshot("mainnet")
    else:
        items, seen = [], set()
        for w in body.addresses:
            a = w.address.strip()
            if a and a not in seen:
                seen.add(a)
                items.append(w)
        if not items:
            raise HTTPException(400, "請至少輸入一個地址")
        if len(items) > MAX_ADDRESSES:
            raise HTTPException(400, f"一次最多 {MAX_ADDRESSES} 個地址")
        results = [exposure.scan_address(w.address, body.network, w.label) for w in items]
        m = market.snapshot(body.network)
    summary = exposure.summarize(results)
    return {"demo": body.demo, "network": body.network, "results": results, "summary": summary,
            "matrix": quantum.matrix_for(summary), "market": m}


@app.post("/api/plan")
def plan(body: PlanIn):
    _check_network(body.network)
    m = market.snapshot(body.network)
    try:
        p = fees.plan_migration([e.model_dump() for e in body.entries], body.dest_type, m["fees"],
                                m["mempool_blocks"], m["price_usd"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"plan": p, "market": m}


@app.get("/api/random")
def random_address(network: str = "mainnet"):
    """從最新區塊隨機抽一個真實地址，示範如何檢查陌生地址（不代表任何人）。"""
    _check_network(network)
    def addrs(txs):
        normal = [t for t in txs if not t["vin"][0].get("is_coinbase")]
        pool = [o["scriptpubkey_address"] for tx in normal for o in tx["vout"] if o.get("scriptpubkey_address")]
        pool += [v["prevout"]["scriptpubkey_address"] for tx in normal for v in tx["vin"]
                 if (v.get("prevout") or {}).get("scriptpubkey_address")]
        return pool

    try:
        # 測試網常出現只有挖礦獎勵的空區塊，所以從最近 15 個區塊中找有一般交易的
        for blk in esplora.get(network, "/blocks"):
            if blk["tx_count"] > 1:
                pages = max(1, min(4, blk["tx_count"] // 25))
                pool = addrs(esplora.get(network, f"/block/{blk['id']}/txs/{random.randrange(pages) * 25}"))
                if pool:
                    return {"address": random.choice(pool), "source": f"區塊 {blk['height']}"}
        # 都是空區塊時，改從記憶池最近的交易抽
        for r in esplora.get(network, "/mempool/recent")[:5]:
            pool = addrs([esplora.get(network, f"/tx/{r['txid']}")])
            if pool:
                return {"address": random.choice(pool), "source": "記憶池中尚未確認的交易"}
    except esplora.ApiError as e:
        raise HTTPException(502, str(e))
    raise HTTPException(502, "最近沒有可抽查的交易，請稍後再試")


@app.post("/api/patrol")
def run_patrol(body: PatrolIn):
    _check_network(body.network)
    if not body.demo:
        if not body.watch:
            raise HTTPException(400, "監測清單是空的")
        if len(body.watch) > MAX_ADDRESSES:
            raise HTTPException(400, f"一次最多 {MAX_ADDRESSES} 個地址")
    safe = [s.strip() for s in body.safe if s.strip()][:5]
    return patrol.run([w.model_dump() for w in body.watch], safe, body.network, body.demo, body.use_ai,
                      body.ai_mode, body.fresh)


@app.post("/api/reset-history")
def reset_history():
    if patrol.HISTORY.exists():
        patrol.HISTORY.unlink()
    return {"ok": True}


# ---------- 自動定時巡檢 ----------

@app.get("/api/schedule")
def schedule_status():
    return scheduler.status()


@app.post("/api/schedule")
def schedule_start(body: ScheduleIn):
    _check_network(body.network)
    if body.interval_min not in scheduler.INTERVALS:
        raise HTTPException(400, f"間隔只能是 {'、'.join(map(str, scheduler.INTERVALS))} 分鐘")
    if not body.demo:
        if not body.watch:
            raise HTTPException(400, "監測清單是空的")
        if len(body.watch) > MAX_ADDRESSES:
            raise HTTPException(400, f"一次最多 {MAX_ADDRESSES} 個地址")
        if body.interval_min < scheduler.REAL_MIN_INTERVAL:
            raise HTTPException(400, f"真實地址最短每 {scheduler.REAL_MIN_INTERVAL} 分鐘巡檢一次，避免對公開 API 查詢太頻繁")
    seen, watch = set(), []
    for w in body.watch:
        a = w.address.strip()
        if a and a not in seen:
            seen.add(a)
            watch.append({"address": a, "label": w.label})
    scheduler.configure({"watch": [] if body.demo else watch, "safe": [s.strip() for s in body.safe if s.strip()][:5],
                         "network": "mainnet" if body.demo else body.network, "demo": body.demo,
                         "interval_min": body.interval_min, "ai": body.ai})
    return scheduler.status()


@app.post("/api/schedule/stop")
def schedule_stop():
    scheduler.stop()
    return scheduler.status()


@app.get("/api/schedule/last")
def schedule_last():
    r = scheduler.last_result()
    if not r:
        raise HTTPException(404, "還沒有自動巡檢的結果")
    return r
