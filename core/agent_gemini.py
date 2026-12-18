"""AI 監測代理的 Gemini 版本（Google AI Studio 的免費 API key 也能用）。

和 Claude 版共用同一份系統提示、唯讀工具、輸出格式與工具實作（agent.py），
差別只在呼叫方式。兩種模式（見 agent.MODES）：
- oneshot：程式先跑完唯讀工具，只呼叫 Gemini 1 次產出報告（免費額度每個模型每天約 20 次，最省）。
- agent：
  1. 工具迴圈：模型自己決定要呼叫哪些唯讀工具，第一輪強制至少呼叫一個工具。
  2. 產出報告：另開一次呼叫，把工具回傳的資料當成文字交給模型，並用 JSON Schema 限制輸出格式。
     分兩段是因為部分 Gemini 模型不接受「工具呼叫 + JSON 輸出」同時開啟。
"""
import json
import os
import re
import time

from google import genai
from google.genai import errors, types

from . import agent as base

FALLBACK_MODEL = "gemini-flash-latest"
MAX_MODELS = 6          # 最新的模型忙碌或額度用完時，依序改用次新的（各模型免費額度分開計算）
TIMEOUT_MS = 60_000     # 單次呼叫最多等 60 秒，展示時不要卡太久
TIME_BUDGET = 150       # 一次巡檢最多花 150 秒換模型重試，超過就改用規則式報告
_client = None
_models = None

BLOCKED = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"}


def api_key() -> str | None:
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


def _client_get() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=api_key(), http_options=types.HttpOptions(timeout=TIMEOUT_MS))
    return _client


def _version_key(name: str):
    """只收文字用的 Flash 與 Flash Lite（不含 image 等）。一般 Flash 排在 Lite 前面；
    同一類版本新的在前，版本號用整數比較，3.10 才會排在 3.8 前面。"""
    m = re.fullmatch(r"gemini-(\d+)(?:\.(\d+))?-flash(-lite)?(-preview)?", name)
    if not m:
        return None
    return (m.group(3) is None, int(m.group(1)), int(m.group(2) or 0), m.group(4) is None)


def candidates() -> list[str]:
    """GEMINI_MODEL 優先；否則從帳號可用的模型中挑最新的幾個 Flash，再接 Flash Lite（免費額度通常包含這兩類）。"""
    global _models
    if os.environ.get("GEMINI_MODEL"):
        return [os.environ["GEMINI_MODEL"]]
    if _models:
        return _models
    names = [(m.name or "").removeprefix("models/") for m in _client_get().models.list()
             if "generateContent" in (m.supported_actions or [])]
    ranked = sorted((n for n in names if _version_key(n)), key=_version_key, reverse=True)
    _models = ranked[:MAX_MODELS] or [FALLBACK_MODEL]
    return _models


def pick_model() -> str:
    return candidates()[0]


def _retryable(e: Exception) -> bool:
    """Google 端忙碌（5xx）、等太久、這個模型的免費額度用完（429，各模型額度分開算），都換下一個模型再試；key 錯等不換。"""
    if isinstance(e, errors.ServerError):
        return True
    if isinstance(e, errors.ClientError) and getattr(e, "code", None) == 429:
        return True
    return "timeout" in type(e).__name__.lower()


def model_name() -> str:
    """給狀態列顯示用，查不到時不丟錯。"""
    try:
        return pick_model()
    except Exception:
        return "Gemini（自動選擇）"


def _declarations() -> list[types.Tool]:
    decls = []
    for t in base.TOOLS:
        d = {"name": t["name"], "description": t["description"]}
        schema = t["input_schema"]
        if schema.get("properties"):
            d["parameters_json_schema"] = {k: v for k, v in schema.items() if k != "additionalProperties"}
        decls.append(types.FunctionDeclaration(**d))
    return [types.Tool(function_declarations=decls)]


def _finish(resp) -> str:
    c = resp.candidates[0] if resp.candidates else None
    if c is None or c.finish_reason is None:
        return "BLOCKED" if resp.prompt_feedback and resp.prompt_feedback.block_reason else ""
    return c.finish_reason.name if hasattr(c.finish_reason, "name") else str(c.finish_reason)


def run(ctx: dict, mode: str = "oneshot") -> dict:
    """依序嘗試候選模型；Google 端忙碌時整輪換下一個模型重來（中途換模型會讓 thought signature 對不上）。"""
    tried, t0 = [], time.monotonic()
    try:
        models = candidates()
    except Exception as e:
        return _error_result(e, [], None)
    for model in models:
        trace = []
        try:
            res = _run_with(model, ctx, trace, mode)
        except Exception as e:
            out_of_time = time.monotonic() - t0 > TIME_BUDGET
            if _retryable(e) and model != models[-1] and not out_of_time:
                tried.append(f"{model}（{_short(e)}）")
                continue
            res = _error_result(e, trace, model)
        if tried:
            res["fallback_from"] = tried
        return res


def _short(e: Exception) -> str:
    code = getattr(e, "code", None)
    return f"HTTP {code}" if code else type(e).__name__


def _run_with(model: str, ctx: dict, trace: list, mode: str) -> dict:
    client = _client_get()
    if mode == "oneshot":
        gathered, tr = base.prefetch(ctx)
        trace.extend(tr)
        return _final_report(client, model, gathered, "", trace)
    tools = _declarations()
    contents = [types.Content(role="user", parts=[types.Part(text=base.TASK_PROMPT)])]
    gathered, notes = [], ""

    for turn in range(base.MAX_TURNS):
        fc_mode = "ANY" if turn == 0 else "AUTO"  # 第一輪一定要先查資料
        resp = client.models.generate_content(
            model=model, contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=base.SYSTEM, tools=tools,
                tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode=fc_mode)),
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            ),
        )
        fr = _finish(resp)
        if fr in BLOCKED or fr == "BLOCKED":
            return {"ok": False, "error": "AI 拒絕處理這次請求", "trace": trace, "model": model}
        if fr == "MAX_TOKENS":
            return {"ok": False, "error": "AI 回應被截斷", "trace": trace, "model": model}
        calls = resp.function_calls or []
        if not calls:
            notes = resp.text or ""
            break
        # 原封不動放回模型這一輪的內容，新版模型需要其中的 thought signature
        contents.append(resp.candidates[0].content)
        parts = []
        for fc in calls:
            args = dict(fc.args or {})
            out = base.execute_tool(fc.name, args, ctx)
            trace.append({"tool": fc.name, "input": args})
            gathered.append({"tool": fc.name, "input": args, "output": json.loads(out)})
            parts.append(types.Part.from_function_response(name=fc.name, response={"result": json.loads(out)}, id=fc.id))
        contents.append(types.Content(role="user", parts=parts))
    else:
        return {"ok": False, "error": f"代理超過 {base.MAX_TURNS} 輪仍未完成", "trace": trace, "model": model}

    return _final_report(client, model, gathered, notes, trace)


def _final_report(client, model: str, gathered: list, notes: str, trace: list) -> dict:
    resp = client.models.generate_content(
        model=model,
        contents=[types.Content(role="user", parts=[types.Part(text=base.report_prompt(gathered, notes))])],
        config=types.GenerateContentConfig(
            system_instruction=base.SYSTEM,
            response_mime_type="application/json",
            response_json_schema=base.OUTPUT_SCHEMA,
        ),
    )
    fr = _finish(resp)
    if fr in BLOCKED or fr == "BLOCKED":
        return {"ok": False, "error": "AI 拒絕處理這次請求", "trace": trace, "model": model}
    if fr == "MAX_TOKENS":
        return {"ok": False, "error": "AI 回應被截斷", "trace": trace, "model": model}
    try:
        return {"ok": True, "report": json.loads(resp.text or ""), "trace": trace, "model": model}
    except json.JSONDecodeError:
        return {"ok": False, "error": "AI 回應格式錯誤", "trace": trace, "model": model}


def _error_result(e: Exception, trace: list, model: str | None) -> dict:
    if isinstance(e, errors.ClientError):
        code, msg = getattr(e, "code", None), str(e)
        if code == 429 and "per day" in msg:
            err = "Gemini 免費額度今天已用完（每個模型每天約 20 次呼叫），已改用規則式報告"
        elif code == 429:
            err = "AI 服務暫時忙碌（超過免費額度的每分鐘次數，稍等一分鐘再試）"
        elif code in (401, 403) or "API_KEY_INVALID" in msg or "API key not valid" in msg:
            err = "API key 無效"
        elif code == 404:
            err = f"找不到模型 {model}（可用環境變數 GEMINI_MODEL 指定）"
        else:
            err = f"AI 服務錯誤（HTTP {code}）"
    elif isinstance(e, errors.ServerError):
        err = f"Google 的 AI 服務忙碌中（HTTP {getattr(e, 'code', '?')}），已改用規則式報告"
    elif "timeout" in type(e).__name__.lower():
        err = f"AI 回應超過 {TIMEOUT_MS // 1000} 秒，已改用規則式報告"
    else:  # 連線失敗等：巡檢改用規則式報告，不讓整個功能壞掉
        err = f"無法完成 AI 呼叫（{type(e).__name__}）"
    return {"ok": False, "error": err, "trace": trace, "model": model}
