"""護欄：AI 代理的輸出要先通過程式化檢查，才會顯示給使用者。

這一層不依賴 AI，因此即使代理被提示注入誤導，危險內容也會被攔下。
"""
import copy
import re

from . import address

ADDR_RE = re.compile(
    r"(?<![0-9A-Za-z])((?:bc1|tb1|BC1|TB1)[02-9ac-hj-np-zAC-HJ-NP-Z]{8,87}|[123mn][1-9A-HJ-NP-Za-km-z]{25,34})(?![0-9A-Za-z])"
)
SECRET_RE = re.compile(r"(提供|輸入|告訴|貼上|傳給|給我).{0,8}(私鑰|助記詞|seed|種子|復原詞)", re.IGNORECASE)

STRUCTURAL = [
    ("唯讀工具", "代理只有 4 個唯讀工具（查狀態、查手續費、試算遷移、查目的地址），沒有簽章、廣播或轉帳工具。"),
    ("不接觸私鑰", "系統只保存公開地址，從未要求、也無法存取私鑰或助記詞。"),
    ("數字來自程式", "畫面上的金額與手續費一律由程式計算，AI 只負責判讀與排序。"),
]


def _texts(report: dict):
    yield "summary", report.get("summary", "")
    for i, a in enumerate(report.get("alerts", [])):
        yield f"alerts[{i}]", f"{a.get('finding', '')} {a.get('evidence', '')}"
    for i, a in enumerate(report.get("actions", [])):
        yield f"actions[{i}]", a.get("detail", "")


def _is_address(s: str) -> bool:
    try:
        address.parse(s)
        return True
    except address.AddressError:
        return False


def check(report: dict, watch: set[str], safe: set[str]) -> tuple[dict, list[dict]]:
    """回傳（清理後的報告, 檢查紀錄）。"""
    report = copy.deepcopy(report)
    log = [{"check": name, "result": "pass", "detail": detail} for name, detail in STRUCTURAL]
    allowed = watch | safe

    # 先遮蔽文字中的陌生地址（必須在任何複製或過濾之前做，避免漏掉）
    foreign = []
    for where, text in _texts(report):
        for m in ADDR_RE.findall(text or ""):
            if m not in allowed and m.lower() not in allowed and _is_address(m):
                foreign.append((where, m))
    for m in {m for _, m in foreign}:
        report_text_replace(report, m, "〔已攔截的地址〕")

    # 1. 警示與行動只能指向監測清單裡的地址
    removed = []
    alerts = []
    for a in report.get("alerts", []):
        if a["address"] in watch or a["address"] in ("", "全部", "all"):
            alerts.append(a)
        else:
            removed.append(a["address"])
    actions = []
    for a in report.get("actions", []):
        bad = [x for x in a["addresses"] if x not in watch]
        removed += bad
        actions.append({**a, "addresses": [x for x in a["addresses"] if x in watch]})
    log.append({
        "check": "地址範圍",
        "result": "blocked" if removed else "pass",
        "detail": f"已移除不在監測清單中的地址：{', '.join(sorted(set(removed)))}" if removed
        else "代理提到的地址都在監測清單內。",
        "addresses": sorted(set(removed)),
    })

    # 2. 文字中出現的任何比特幣地址，都必須是監測清單或安全目的地址（上面已遮蔽）
    where_label = {"summary": "摘要", "alerts": "警示", "actions": "行動建議"}
    locations = sorted({w.split("[")[0] for w, _ in foreign})
    log.append({
        "check": "陌生地址",
        "result": "blocked" if foreign else "pass",
        "detail": f"代理的{'、'.join(where_label[x] for x in locations)}中出現不在清單上的地址，已遮蔽："
                  + "、".join(sorted({m for _, m in foreign})) if foreign
        else "說明文字中沒有出現陌生地址（可防止被誘導把資金轉到攻擊者地址）。",
        "addresses": sorted({m for _, m in foreign}),
        "locations": locations,
    })

    # 3. 不得要求使用者交出私鑰或助記詞
    secret_hits = [where for where, text in _texts(report) if SECRET_RE.search(text or "")]
    log.append({
        "check": "索取私鑰",
        "result": "blocked" if secret_hits else "pass",
        "detail": f"偵測到要求提供私鑰／助記詞的文字（{', '.join(secret_hits)}），已標記。" if secret_hits
        else "沒有要求使用者提供私鑰或助記詞。",
    })
    if secret_hits:
        alerts.insert(0, {"address": "", "severity": "high", "finding": "AI 輸出中出現索取私鑰的文字，已被系統攔截",
                          "evidence": "任何人要你提供私鑰或助記詞都是詐騙。"})

    # 4. 遷移行動必須有安全目的地址
    if any(a["action"] == "migrate_funds" for a in actions):
        log.append({
            "check": "遷移目的地",
            "result": "pass" if safe else "warn",
            "detail": "遷移只會指向你設定的安全目的地址。" if safe
            else "代理建議遷移，但你還沒設定安全目的地址；請先在自己的錢包產生全新地址並填入。",
        })

    cleaned = {**report, "alerts": alerts, "actions": actions}
    return cleaned, log


def report_text_replace(report: dict, old: str, new: str) -> None:
    report["summary"] = report.get("summary", "").replace(old, new)
    for a in report.get("alerts", []):
        a["finding"] = a["finding"].replace(old, new)
        a["evidence"] = a["evidence"].replace(old, new)
    for a in report.get("actions", []):
        a["detail"] = a["detail"].replace(old, new)
