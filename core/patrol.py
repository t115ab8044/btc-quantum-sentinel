"""巡檢：掃描監測清單 → 和上次比較 → 規則式警示 → AI 代理判讀 → 護欄檢查。"""
import hashlib
import json
import threading
import time
from pathlib import Path

from . import address, agent, exposure, market, policy

ROOT = Path(__file__).resolve().parent.parent
HISTORY = ROOT / "state" / "history.json"
DEMO = ROOT / "data" / "demo.json"
AI_CACHE = ROOT / "state" / "ai_cache.json"
_lock = threading.Lock()


def btc(sats: int) -> str:
    return f"{sats / 1e8:.8f}".rstrip("0").rstrip(".") + " BTC"


# ---------- 示範資料 ----------

def demo_results() -> tuple[list[dict], dict]:
    """回傳（本次結果, 上次快照）。資料是虛構的，用來穩定展示每一種狀況。"""
    data = json.loads(DEMO.read_text(encoding="utf-8"))
    current, prev_rows = [], {}
    for a in data["addresses"]:
        parsed = {"address": a["address"], "network": "mainnet", "type": a["type"],
                  "label": address.TYPE_LABELS[a["type"]]}
        r = exposure.classify(parsed, a["current"], a["utxo_values"], a.get("reveal_tx"))
        r.update(label=a["label"], url=None, demo=True)
        current.append(r)
        p = exposure.classify(parsed, a["previous"], None, None)
        prev_rows[a["address"]] = _row(p)
    prev = {"time": data["previous_time"], "fees": data["previous_fees"], "rows": prev_rows}
    return current, prev


# ---------- 快照與差異 ----------

def _row(r: dict) -> dict:
    return {"exposure": r["exposure"], "balance": r["balance_sats"], "in_flight": r["in_flight_spend"],
            "pending_out": r["pending_out_sats"]}


def _snapshot(results: list[dict], m: dict) -> dict:
    return {"time": int(time.time()), "fees": m["fees"],
            "rows": {r["address"]: _row(r) for r in results if r.get("status") == "ok"}}


def diff(prev: dict | None, results: list[dict], m: dict) -> list[dict]:
    if not prev:
        return [{"address": "", "change": "first_run", "text": "這是第一次巡檢，之後會和這次的結果比較。"}]
    out = []
    for r in results:
        if r.get("status") != "ok":
            continue
        p = prev["rows"].get(r["address"])
        a = r["address"]
        if p is None:
            out.append({"address": a, "change": "added", "text": "新加入監測清單。"})
            continue
        if r["exposure"] == "long" and p["exposure"] != "long":
            out.append({"address": a, "change": "new_exposure",
                        "text": f"由「{exposure.EXPOSURE_INFO[p['exposure']][1]}」變成「長期曝險」：公鑰已在鏈上公開。"})
        if r["in_flight_spend"] and not p["in_flight"]:
            out.append({"address": a, "change": "new_in_flight",
                        "text": f"記憶池出現新的未確認轉出 {btc(r['pending_out_sats'])}。"})
        if r["balance_sats"] != p["balance"]:
            d = r["balance_sats"] - p["balance"]
            out.append({"address": a, "change": "balance_change",
                        "text": f"已確認餘額{'增加' if d > 0 else '減少'} {btc(abs(d))}。"})
    pf, nf = prev.get("fees", {}).get("fastestFee"), m["fees"].get("fastestFee")
    if pf and nf and abs(nf - pf) / pf >= 0.5:
        out.append({"address": "", "change": "fee_change",
                    "text": f"最快手續費從 {pf} 變成 {nf} sat/vB。"})
    return out


# ---------- 規則式警示 ----------

def rule_alerts(results: list[dict], changes: list[dict]) -> list[dict]:
    alerts = []
    newly = {c["address"] for c in changes if c["change"] == "new_exposure"}
    for r in results:
        if r.get("status") != "ok":
            alerts.append({"address": r["address"], "severity": "low", "finding": "地址無法檢查",
                           "evidence": r.get("error", "")})
            continue
        a = r["address"]
        if r["in_flight_spend"]:
            alerts.append({"address": a, "severity": "high", "finding": "記憶池有未確認的轉出交易",
                           "evidence": f"正在轉出 {btc(r['pending_out_sats'])}。如果不是你發起的，私鑰可能已經外洩。"})
        if r["exposure"] == "long":
            alerts.append({"address": a, "severity": "medium",
                           "finding": "剛變成長期曝險" if a in newly else "長期曝險",
                           "evidence": f"公鑰已公開，地址內還有 {btc(r['balance_sats'])}。"})
        if r["funded_count"] > 1 and r["balance_sats"] > 0:
            alerts.append({"address": a, "severity": "low", "finding": "地址重複使用",
                           "evidence": f"收過 {r['funded_count']} 筆款項。"})
    return alerts


def fallback_report(results: list[dict], alerts: list[dict], m: dict) -> dict:
    """沒有 AI 時，用規則產生和 AI 相同格式的報告。"""
    ok = [r for r in results if r.get("status") == "ok"]
    actions = []
    flight = [r["address"] for r in ok if r["in_flight_spend"]]
    if flight:
        actions.append({"priority": "P1", "action": "investigate_unexpected_spend", "addresses": flight,
                        "fee_tier": "none", "detail": "確認這筆轉出是不是你本人發起的；如果不是，立刻停止使用這組錢包。"})
    long_ = [r["address"] for r in ok if r["exposure"] == "long"]
    if long_:
        low = m["fees"]["hourFee"] <= 10
        actions.append({"priority": "P2", "action": "migrate_funds" if low else "wait_for_lower_fees",
                        "addresses": long_, "fee_tier": "hourFee" if low else "economyFee",
                        "detail": f"目前 1 小時費率 {m['fees']['hourFee']} sat/vB，"
                                  + ("手續費不高，適合把曝險資金遷移到全新地址。" if low else "手續費偏高，可以等費率下降再遷移。")})
    reuse = [r["address"] for r in ok if r["funded_count"] > 1 and r["balance_sats"] > 0]
    if reuse:
        actions.append({"priority": "P3", "action": "stop_address_reuse", "addresses": reuse, "fee_tier": "none",
                        "detail": "之後收款請每次產生新地址。"})
    if not actions:
        actions.append({"priority": "P3", "action": "keep_monitoring", "addresses": [], "fee_tier": "none",
                        "detail": "目前沒有需要處理的風險，維持定期巡檢即可。"})
    status = "urgent" if any(a["severity"] == "high" for a in alerts) else \
        "attention" if any(a["severity"] == "medium" for a in alerts) else "normal"
    exposed = sum(r["balance_sats"] for r in ok if r["exposure"] == "long")
    summary = f"共檢查 {len(ok)} 個地址，長期曝險資金 {btc(exposed)}。" + \
        (f"有 {len(flight)} 個地址出現未確認轉出，請優先確認。" if flight else "")
    return {"overall_status": status, "summary": summary, "alerts": alerts, "actions": actions}


# ---------- 安全目的地址 ----------

def check_destinations(dests: list[str], network: str) -> list[dict]:
    out = []
    for d in dests:
        r = exposure.scan_address(d, network)
        if r["status"] != "ok":
            out.append({"address": d, "ok": False, "issue": r.get("error", "無法檢查")})
            continue
        issues = []
        if r["tx_count"] > 0 or r["pending_in_sats"] > 0:
            issues.append("這個地址已經使用過，請改用全新地址")
        if r["type"] == "p2tr":
            issues.append("Taproot 地址收款就會公開公鑰，不適合用來躲避量子風險")
        out.append({"address": r["address"], "type": r["type"], "ok": not issues, "issue": "；".join(issues)})
    return out


# ---------- 示範資料的 AI 報告快取 ----------
# 示範資料是固定的，同樣的設定不必每次都花 AI 額度。快取存的是 AI 的原始報告，
# 顯示前仍會重新通過護欄；畫面上會標示「快取結果」與產生時間。真實地址不使用快取。

def _cache_key(ai_mode: str, dest_type: str, safe: list[str]) -> str:
    raw = json.dumps({"demo": hashlib.sha256(DEMO.read_bytes()).hexdigest(), "provider": agent.provider(),
                      "mode": ai_mode, "dest_type": dest_type, "safe": sorted(safe)}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _cache_load() -> dict:
    try:
        return json.loads(AI_CACHE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _cache_save(key: str, res: dict) -> None:
    with _lock:
        cache = _cache_load()
        cache[key] = {"report": res["report"], "model": res.get("model"), "trace": res["trace"],
                      "time": int(time.time())}
        AI_CACHE.parent.mkdir(exist_ok=True)
        AI_CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------- 巡檢主流程 ----------

def run(watch: list[dict], safe_dests: list[str], network: str, demo: bool, use_ai: bool = True,
        ai_mode: str = "oneshot", fresh: bool = False, ai_gate=None) -> dict:
    """ai_mode：oneshot（每次巡檢只呼叫 AI 1 次）或 agent（AI 自己選工具）。fresh：示範模式不用快取，重新呼叫 AI。
    ai_gate：自動巡檢用。收到本次的變化清單，回傳「不呼叫 AI 的原因」或 None（照常呼叫）。"""
    t0 = time.perf_counter()
    m = market.snapshot(network if not demo else "mainnet")
    if demo:
        results, prev = demo_results()
    else:
        seen, results = set(), []
        for w in watch:
            key = w["address"].strip()
            if key and key not in seen:
                seen.add(key)
                results.append(exposure.scan_address(key, network, w.get("label", "")))
        with _lock:
            hist = json.loads(HISTORY.read_text(encoding="utf-8")) if HISTORY.exists() else {}
        prev = hist.get(network)

    changes = diff(prev, results, m)
    alerts = rule_alerts(results, changes)
    dests = check_destinations(safe_dests, network) if safe_dests else []
    good_dests = [d for d in dests if d["ok"]]
    dest_type = good_dests[0]["type"] if good_dests else "p2wpkh"

    ctx = {"results": results, "diff": changes, "rule_alerts": alerts, "market": m, "dest_type": dest_type,
           "safe_destinations": {"destinations": dests,
                                 "note": "未設定時，遷移試算以全新 P2WPKH 地址為目的地" if not dests else ""}}

    model, fallback_from, cached_at, called, note = None, [], None, False, None
    ai_mode = ai_mode if ai_mode in agent.MODES else "oneshot"
    if use_ai and agent.available() and ai_gate:
        note = ai_gate(changes)
        use_ai = note is None
    if note:
        mode, report, err, trace = "rules", fallback_report(results, alerts, m), None, []
    elif use_ai and agent.available():
        key = _cache_key(ai_mode, dest_type, [d["address"] for d in good_dests]) if demo else None
        hit = _cache_load().get(key) if key and not fresh else None
        if hit:
            res = {"ok": True, "report": hit["report"], "trace": hit["trace"], "model": hit["model"]}
            cached_at = hit["time"]
        else:
            res, called = agent.run(ctx, ai_mode), True
            if res["ok"] and key:
                _cache_save(key, res)
        model, fallback_from = res.get("model"), res.get("fallback_from", [])
        if res["ok"]:
            mode, report, err = "ai", res["report"], None
        else:
            mode, report, err = "rules", fallback_report(results, alerts, m), res["error"]
        trace = res["trace"]
    else:
        mode, report, err, trace = "rules", fallback_report(results, alerts, m), \
            ("未設定 AI 的 API key（ANTHROPIC_API_KEY 或 GEMINI_API_KEY），改用規則式巡檢" if use_ai else None), []

    watch_set = {r["address"] for r in results}
    safe_set = {d["address"] for d in good_dests}
    report, guard = policy.check(report, watch_set, safe_set)

    if not demo:
        with _lock:
            hist = json.loads(HISTORY.read_text(encoding="utf-8")) if HISTORY.exists() else {}
            hist[network] = _snapshot(results, m)
            HISTORY.parent.mkdir(exist_ok=True)
            HISTORY.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")

    summary = exposure.summarize(results)
    return {
        "time": int(time.time()),
        "demo": demo,
        "network": network,
        "elapsed": round(time.perf_counter() - t0, 2),
        "market": m,
        "results": results,
        "summary": summary,
        "previous_time": prev["time"] if prev else None,
        "changes": changes,
        "agent": {"mode": mode, "model": model if mode == "ai" else None, "fallback_from": fallback_from,
                  "ai_mode": ai_mode, "cached_at": cached_at, "error": err, "trace": trace,
                  "called": called, "note": note},
        "report": report,
        "guard": guard,
        "destinations": dests,
        "dest_type": dest_type,
    }
