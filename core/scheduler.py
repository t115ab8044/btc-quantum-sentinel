"""自動定時巡檢：伺服器背景執行緒，依設定的間隔自動巡檢，並記錄每次結果。

省額度的規則：
- 只有出現「重要變化」（新曝險、未確認轉出、餘額變動、新增地址、第一次巡檢）才呼叫 AI；
  沒變化就用規則式報告，不花 AI 額度。手續費波動不算，因為低費率時很容易來回跳動。
- 自動巡檢每天最多呼叫 AI AI_DAILY_CAP 次，把額度留給手動巡檢與現場展示。

通知：比較這次和上次的中、高風險警示，出現新的警示或整體狀態變差時標記 notify，
由網頁顯示瀏覽器通知。設定與紀錄存在 state/schedule.json，伺服器重開後會繼續巡檢。
"""
import json
import threading
import time
from pathlib import Path

from . import patrol

STATE = Path(__file__).resolve().parent.parent / "state" / "schedule.json"
AI_DAILY_CAP = 10
LOG_SIZE = 30
INTERVALS = (1, 5, 15, 30, 60)       # 分鐘
REAL_MIN_INTERVAL = 5                # 真實地址最短 5 分鐘，對公開 API 保持禮貌
AI_TRIGGERS = {"first_run", "added", "new_exposure", "new_in_flight", "balance_change"}
RANK = {"normal": 0, "attention": 1, "urgent": 2}

_lock = threading.Lock()
_wake = threading.Event()
_state = {"config": None, "log": [], "ai_usage": {"date": "", "count": 0}, "last": None,
          "prev_sig": None, "prev_status": None}
_runtime = {"next_at": None, "running": False, "thread": None}


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _save() -> None:
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(_state, ensure_ascii=False), encoding="utf-8")


def _load() -> None:
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
        _state.update({k: data[k] for k in _state if k in data})
    except (FileNotFoundError, json.JSONDecodeError):
        pass


def ai_used_today() -> int:
    u = _state["ai_usage"]
    return u["count"] if u["date"] == _today() else 0


def _gate(changes: list[dict]) -> str | None:
    if not any(c["change"] in AI_TRIGGERS for c in changes):
        return "和上次相比沒有重要變化，這次不呼叫 AI，改用規則式報告（節省額度）。"
    if ai_used_today() >= AI_DAILY_CAP:
        return f"自動巡檢今天已呼叫 AI {AI_DAILY_CAP} 次，達到每日上限，改用規則式報告。"
    return None


def _signature(report: dict) -> list[str]:
    return sorted({f"{a.get('address', '')}|{a['finding']}" for a in report["alerts"]
                   if a["severity"] in ("high", "medium")})


def _run_once(cfg: dict) -> None:
    t = int(time.time())
    try:
        res = patrol.run(cfg["watch"], cfg["safe"], cfg["network"], cfg["demo"], use_ai=cfg["ai"],
                         ai_mode="oneshot", ai_gate=_gate)
    except Exception as e:  # 網路錯誤等：記錄下來，下次照常巡檢
        entry = {"id": t, "time": t, "status": None, "summary": "", "error": f"巡檢失敗：{e}",
                 "notify": False, "new_alerts": [], "changes": [], "mode": "error"}
        with _lock:
            _state["log"] = ([entry] + _state["log"])[:LOG_SIZE]
            _save()
        return

    report, ag = res["report"], res["agent"]
    labels = {r["address"]: r.get("label", "") for r in res["results"]}
    sig = _signature(report)
    with _lock:
        prev_sig, prev_status = _state["prev_sig"], _state["prev_status"]
        new = [s for s in sig if prev_sig is None or s not in prev_sig]
        worse = prev_status is not None and RANK[report["overall_status"]] > RANK[prev_status]
        new_alerts = [{"severity": a["severity"], "finding": a["finding"], "address": a.get("address", ""),
                       "label": labels.get(a.get("address", ""), "")}
                      for a in report["alerts"] if f"{a.get('address', '')}|{a['finding']}" in new]
        if ag["called"]:
            if _state["ai_usage"]["date"] != _today():
                _state["ai_usage"] = {"date": _today(), "count": 0}
            _state["ai_usage"]["count"] += 1
        entry = {"id": res["time"], "time": res["time"], "status": report["overall_status"],
                 "summary": report["summary"], "mode": ag["mode"], "model": ag["model"],
                 "cached": bool(ag["cached_at"]), "note": ag["note"], "error": ag["error"],
                 "changes": [c["text"] for c in res["changes"]],
                 "new_alerts": new_alerts, "notify": bool(new_alerts) or worse, "elapsed": res["elapsed"]}
        _state.update(prev_sig=sig, prev_status=report["overall_status"], last=res)
        _state["log"] = ([entry] + _state["log"])[:LOG_SIZE]
        _save()


def _loop() -> None:
    while True:
        with _lock:
            cfg = _state["config"]
            due = cfg and cfg.get("enabled") and time.time() >= (_runtime["next_at"] or 0)
        if due:
            _runtime["running"] = True
            try:
                _run_once(cfg)
            finally:
                _runtime["running"] = False
            with _lock:
                if _state["config"] is cfg:   # 執行期間設定沒被換掉，才排下一次
                    _runtime["next_at"] = time.time() + cfg["interval_min"] * 60
            continue
        with _lock:
            wait = ((_runtime["next_at"] or 0) - time.time()) if cfg and cfg.get("enabled") else 3600
        _wake.wait(max(1, min(wait, 3600)))
        _wake.clear()


def start() -> None:
    """伺服器啟動時呼叫。讀回上次設定；如果上次是開著的，馬上巡檢一次再繼續排程。"""
    if _runtime["thread"]:
        return
    _load()
    _runtime["next_at"] = time.time()
    th = threading.Thread(target=_loop, name="auto-patrol", daemon=True)
    _runtime["thread"] = th
    th.start()


def configure(cfg: dict) -> None:
    with _lock:
        same_target = _state["config"] and all(_state["config"].get(k) == cfg[k]
                                                for k in ("watch", "network", "demo"))
        if not same_target:   # 換了監測對象，警示的比較基準重來
            _state["prev_sig"] = _state["prev_status"] = None
        _state["config"] = {**cfg, "enabled": True, "since": int(time.time())}
        _runtime["next_at"] = time.time()   # 立刻巡檢一次
        _save()
    _wake.set()


def stop() -> None:
    with _lock:
        if _state["config"]:
            _state["config"]["enabled"] = False
        _runtime["next_at"] = None
        _save()
    _wake.set()


def status() -> dict:
    with _lock:
        cfg = _state["config"] or {}
        return {"enabled": bool(cfg.get("enabled")), "interval_min": cfg.get("interval_min"),
                "ai": cfg.get("ai"), "demo": cfg.get("demo"), "network": cfg.get("network"),
                "addresses": len(cfg.get("watch") or []), "since": cfg.get("since"),
                "next_at": _runtime["next_at"] if cfg.get("enabled") else None,
                "running": _runtime["running"], "ai_used_today": ai_used_today(), "ai_daily_cap": AI_DAILY_CAP,
                "intervals": INTERVALS, "real_min_interval": REAL_MIN_INTERVAL, "log": _state["log"][:15],
                "now": time.time()}


def last_result() -> dict | None:
    with _lock:
        return _state["last"]
