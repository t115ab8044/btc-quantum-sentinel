"""建置期末專題的繳交文件（簡報與說明文件）。

執行：.venv/bin/python scripts/build_docs.py

產出（都在 deliverables/）：
- src/presentation.html、成果簡報.pdf          16:9 簡報，17 頁，每頁 1280x720（含獨立影片頁與附錄分工表／AI 使用說明）
- src/ai_usage.html、AI工具使用說明.pdf        由 AI工具使用說明.md 轉成 A4 PDF
- src/qa_prep.html、QA問答準備.pdf             由 QA問答準備.md 轉成 A4 PDF（同一套樣式，每題一張卡片）
- 組員名單與分工表_範本.md／.pdf               保留 [待填] 欄位的範本
- 組員名單與分工表.md／.pdf                    只有在 team.json 存在時才產生的正式版
- team.json.example                            組員資料的填寫範例
- tmp/pdf_preview/*.png                        每個 PDF 每一頁的預覽圖
- tmp/overflow_report.json                     簡報每一頁的溢出檢查結果

組員資料：把 deliverables/team.json.example 複製成 deliverables/team.json 並填入真實資料後重新執行。
沒有 team.json 時，封面與分工表一律顯示 [待填] 佔位文字，不會產生任何姓名。

不修改任何核心程式碼。簡報中的圖表數字直接讀自 results/eval_landscape_raw.json。
"""
import html
import json
import os
import re
import shutil
import sys
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "deliverables"
SRC = OUT / "src"
ASSETS = SRC / "assets"
SHOTS = OUT / "screenshots"
TMP = OUT / "tmp"
PREVIEW = TMP / "pdf_preview"
WORK = TMP / "build"
TEAM_JSON = OUT / "team.json"
TEAM_EXAMPLE = OUT / "team.json.example"
AI_MD = OUT / "AI工具使用說明.md"
QA_MD = OUT / "QA問答準備.md"

EMOJI_FONT = Path("/mnt/c/Windows/Fonts/seguiemj.ttf")
# 沒有 root 權限時，Chromium 需要的系統函式庫（libnss3 等）放在這個使用者目錄
USER_LIBS = Path.home() / ".cache" / "playwright-userlibs" / "usr" / "lib" / "x86_64-linux-gnu"

TITLE = "比特幣量子風險哨兵（PoC）"
COURSE = "專題方向二「AI 輔助實作與 PoC 產品開發」期末專題"
DATE = "2026-12-22"
GUIDE_URL = "https://claude.ai/artifact/CXveYjdQC6kZMHn4sQKYHB"
REPO_URL = "https://github.com/t115ab8044/btc-quantum-sentinel"
VIDEO_URL = "https://youtu.be/DBF-fBjRwUI"
RUN_CMD = "python -m uvicorn app:app --port 8770"
TOTAL = 17
FONT = '"Microsoft JhengHei","Segoe UI Emoji",sans-serif'

TODO = "[待填"
MEMBER_FIELDS = [
    ("name", "組員姓名"),
    ("student_id", "學號"),
    ("tasks", "負責項目"),
    ("contribution", "貢獻比例 %"),
    ("highlights", "口頭報告可說明之核心成果"),
]

# 簡報用的截圖局部：(來源檔, 裁切範圍 left, top, right, bottom)。只裁切、不修改畫面內容。
CROPS = {
    "01_scan": ("01_scan.png", (540, 105, 1410, 685)),
    "02_plan_taproot_warn": ("02_plan_taproot_warn.png", (540, 185, 1410, 765)),
    "02_plan_pq": ("02_plan_pq.png", (540, 110, 1410, 690)),
    "03_quantum": ("03_quantum.png", (533, 204, 1418, 794)),
    "04_ai_patrol": ("04_ai_patrol.png", (545, 332, 1405, 1172)),
    "04_ai_guardrail": ("04_ai_guardrail.png", (545, 96, 1405, 826)),
    "05_auto_patrol_round2": ("05_auto_patrol_round2.png", (533, 204, 1418, 794)),
    "06_live_random": ("06_live_random.png", (195, 55, 1405, 862)),
}


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------- 組員資料 ----------

def todo(label: str) -> str:
    return f"[待填：{label}]"


def filled(value) -> bool:
    return bool(str(value or "").strip()) and not str(value).strip().startswith(TODO)


def load_team() -> dict:
    """讀取 team.json；檔案不存在或欄位留空時，一律回傳 [待填] 佔位文字。"""
    raw = {}
    if TEAM_JSON.exists():
        raw = json.loads(TEAM_JSON.read_text(encoding="utf-8"))
    members = []
    for m in raw.get("members", []):
        row = {k: (str(m.get(k)).strip() if filled(m.get(k)) else todo(label)) for k, label in MEMBER_FIELDS}
        if filled(m.get("name")):
            members.append(row)
    return {
        "exists": TEAM_JSON.exists(),
        "group": str(raw["group"]).strip() if filled(raw.get("group")) else todo("組別"),
        "date": str(raw["date"]).strip() if filled(raw.get("date")) else DATE,
        "members": members,
    }


DEFAULT_ROLES = [
    {
        "name": "[待填：組員姓名]",
        "student_id": "[待填：學號]",
        "tasks": "程式碼與儲存庫（核心模組、Claude／Gemini 代理、護欄、自動巡檢、`eval.py`）、操作與使用說明（`guide`／`manual`）、產品執行方式",
        "contribution": "[待填：貢獻比例 %]",
        "highlights": "說明「只監測、不簽章」架構、0.11% 交易大小誤差、護欄 10/10 攔截與先複製後遮蔽 bug 修正、一次判讀與斷路器設計",
    },
    {
        "name": "[待填：組員姓名]",
        "student_id": "[待填：學號]",
        "tasks": "成果簡報 PDF（17 頁設計與圖表）、展示影片錄製與字幕／分鏡口播稿、AI 工具使用說明、組員名單與分工表彙整、現場展示控場",
        "contribution": "[待填：貢獻比例 %]",
        "highlights": "說明 6 步實機展示流程（含 1 分鐘兩輪自動巡檢去重與主網真實地址抽查）、AI 協作揭露內容與現場異常備援流程",
    },
    {
        "name": "[待填：組員姓名]",
        "student_id": "[待填：學號]",
        "tasks": "口頭報告前半場（簡報 P1–P6）、查核主網痛點實測數據與外部標準引用（NIST FIPS 204/205、IR 8547、BIP-360）",
        "contribution": "[待填：貢獻比例 %]",
        "highlights": "主講專題動機、小林假設情境、主網 12 區塊（1,188 筆交易）找零曝險 43.5% 與 Taproot 3.6% 數據、方案比較與「只監測、不簽章」架構",
    },
    {
        "name": "[待填：組員姓名]",
        "student_id": "[待填：學號]",
        "tasks": "口頭報告後半場（簡報 P7–P15）、實測驗收網頁 5 分頁與使用說明、查核系統限制揭露、統整 QA 問答演練",
        "contribution": "[待填：貢獻比例 %]",
        "highlights": "主講實機介面展示（曝險、手續費與抗量子、AI 巡檢與護欄、自動巡檢與抽查）、AI 協作驗證實例、8 項指標、已知限制與未來發展",
    },
]


def write_team_example() -> None:
    example = {
        "_說明": "複製成 team.json 後填入真實資料，再執行 .venv/bin/python scripts/build_docs.py。"
                 "欄位留空或保留 [待填…] 時，文件會顯示佔位文字。已預填 4 人分工，只需補組別、姓名、學號與貢獻比例。",
        "group": todo("組別"),
        "date": DATE,
        "members": DEFAULT_ROLES,
    }
    TEAM_EXAMPLE.write_text(json.dumps(example, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------- 簡報 ----------

DECK_CSS = """
@page { size: 1280px 720px; margin: 0; }
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:1280px;background:#f3f4f7}
body{font-family:__FONT__;color:#14161b;-webkit-print-color-adjust:exact;print-color-adjust:exact}
.slide{width:1280px;height:720px;position:relative;overflow:hidden;background:#f3f4f7;break-after:page;
  padding:30px 48px 44px;display:flex;flex-direction:column}
.slide:last-child{break-after:auto}
.kicker{font-size:13px;font-weight:700;color:#e8780a;letter-spacing:1px}
h2{font-size:29px;line-height:38px;font-weight:700;margin-top:2px}
.lead{font-size:15px;line-height:22px;color:#4a5160;margin-top:4px}
.body{flex:1;min-height:0;margin-top:14px;display:flex;gap:18px}
.col{flex:1;min-width:0;display:flex;flex-direction:column;gap:12px}
.foot{position:absolute;left:48px;right:48px;bottom:14px;display:flex;justify-content:space-between;
  font-size:12px;line-height:16px;color:#7a8190}
.foot b{color:#14161b;font-weight:700}
.card{background:#fff;border:1px solid #dfe2e8;border-radius:12px;padding:14px 16px}
.card h3{font-size:16px;line-height:22px;font-weight:700;margin-bottom:6px}
.card p,.card li{font-size:14px;line-height:21px;color:#2b303a}
ul{padding-left:18px}
li{margin-top:3px}
b,strong{font-weight:700}
.hl{color:#e8780a;font-weight:700}
.muted{color:#6a7180}
.small{font-size:12.5px;line-height:18px;color:#6a7180}
code{font-family:"DejaVu Sans Mono",Consolas,monospace;font-size:.9em;background:#eef0f4;border-radius:4px;padding:1px 5px}
.badge{display:inline-block;font-size:12px;line-height:18px;font-weight:700;border-radius:5px;padding:0 7px;white-space:nowrap}
.b-high{background:#fdecea;color:#c62828}
.b-mid{background:#fff3dc;color:#a85f00}
.b-ok{background:#e6f4e7;color:#2e7d32}
.b-info{background:#eceef2;color:#3d4452}
.b-brand{background:#fdebd6;color:#b45c00}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid #dfe2e8;border-radius:12px;overflow:hidden}
th{font-size:13px;line-height:18px;text-align:left;color:#4a5160;background:#f0f1f5;padding:7px 12px;font-weight:700}
td{font-size:13.5px;line-height:19px;padding:7px 12px;border-top:1px solid #e6e8ed;vertical-align:top;color:#2b303a}
td:first-child{font-weight:700;color:#14161b}
.kpis{display:flex;gap:14px}
.kpi{flex:1;background:#fff;border:1px solid #dfe2e8;border-top:4px solid #e8780a;border-radius:12px;padding:12px 16px}
.kpi .v{font-size:38px;line-height:52px;font-weight:700;color:#14161b}
.kpi .v small{line-height:1;font-size:18px;font-weight:700;color:#6a7180}
.kpi .t{font-size:14px;line-height:20px;font-weight:700;margin-top:2px}
.kpi .s{font-size:12.5px;line-height:18px;color:#6a7180;margin-top:2px}
.steps{display:flex;gap:14px}
.step{flex:1;background:#fff;border:1px solid #dfe2e8;border-radius:12px;padding:12px 16px;position:relative}
.step .n{display:inline-block;width:26px;height:26px;border-radius:13px;background:#e8780a;color:#fff;font-weight:700;
  font-size:14px;line-height:26px;text-align:center;margin-right:8px}
.step h3{display:inline;font-size:16px;line-height:26px}
.step p{font-size:13.5px;line-height:20px;color:#2b303a;margin-top:6px}
.banner{background:#14161b;color:#f4f1ec;border-radius:12px;padding:12px 18px;font-size:14.5px;line-height:22px}
.banner b{color:#f6a548}
.note{background:#fff7ea;border:1px solid #f3d9ae;border-radius:10px;padding:8px 12px;font-size:12.5px;line-height:18px;color:#6b4a12}
.shot{flex:1;min-width:0;display:flex;flex-direction:column;align-items:center}
.shot img{display:block;height:384px;border:1px solid #cfd3db;border-radius:10px;background:#fff}
.shot .cap{align-self:stretch;margin-top:8px;font-size:14.5px;line-height:20px;font-weight:700}
.shot .cap span{font-weight:400;font-size:12px;color:#7a8190;margin-left:6px}
.shot ul{align-self:stretch;margin-top:2px}
.shot li{font-size:13px;line-height:19px;color:#2b303a;margin-top:2px}
svg text{font-family:__FONT__}
/* 各頁微調：讓內容填滿版面、維持可讀字級 */
#p2 .col{gap:20px;justify-content:center}
#p2 .step{padding:18px 20px}
#p2 .step p{font-size:15px;line-height:23px}
#p2 .banner{font-size:16px;line-height:26px;padding:16px 22px}
#p2 .kpi{padding:16px 20px 18px}
#p2 .kpi .v{font-size:54px;line-height:72px}
#p2 .kpi .t{font-size:16px;line-height:24px}
#p2 .kpi .s{font-size:13.5px;line-height:20px}
#p3 .card p,#p3 .card li{font-size:15px;line-height:24px}
#p3 .col:last-child{justify-content:center;gap:16px}
#p3 td{font-size:14.5px;line-height:22px;padding:14px 12px}
#p3 .note{font-size:14px;line-height:22px;padding:12px 16px}
#p5 .col{justify-content:center;gap:18px}
#p5 th{font-size:14px;padding:10px 14px}
#p5 td{font-size:15px;line-height:23px;padding:15px 14px}
#p5 .banner{font-size:15.5px;line-height:25px;padding:16px 22px}
#p6 .col:last-child .card{flex:1;display:flex;flex-direction:column;justify-content:center}
#p6 .col:last-child .card p{font-size:14px;line-height:21px}
#p11 .col:last-child .card{flex:1;display:flex;flex-direction:column;justify-content:center}
#p11 .col:last-child .card p{font-size:13.5px;line-height:20px}
#p12 .col{justify-content:center;gap:16px}
#p12 td{font-size:14px;line-height:20px;padding:13px 12px}
#p12 .note{font-size:14px;line-height:22px;padding:14px 16px}
#p13 td{font-size:14px;line-height:20px;padding:12px}
#p13 .card li{font-size:15px;line-height:23px}
#p14 .col{justify-content:center}
#p14 .card{padding:18px 20px}
#p14 .card h3{font-size:17px;line-height:24px}
#p14 .card p{font-size:15px;line-height:24px}
#p14 .banner{font-size:16px;line-height:26px}
/* 封面 */
.cover{background:radial-gradient(circle at 1150px 60px,#e8780a55 0px,#e8780a00 420px),#14161b;color:#f4f1ec;padding:0}
.cover .bar{position:absolute;left:0;top:0;bottom:0;width:14px;background:#e8780a}
.cover .in{position:absolute;left:84px;right:84px;top:92px}
.cover .tag{display:inline-block;border:1px solid #e8780a;color:#f6a548;border-radius:16px;padding:3px 14px;font-size:14px;line-height:22px}
.cover h1{font-size:58px;line-height:74px;font-weight:700;margin-top:22px;color:#fff}
.cover .sub{font-size:21px;line-height:32px;color:#d9d4cb;margin-top:12px}
.cover .sub b{color:#f6a548}
.cover .meta{position:absolute;left:84px;right:84px;bottom:64px;display:flex;gap:16px}
.cover .mbox{background:#1e2128;border:1px solid #343945;border-radius:12px;padding:12px 18px}
.cover .mbox .k{font-size:12.5px;line-height:18px;color:#9aa1b0}
.cover .mbox .v{font-size:17px;line-height:26px;color:#fff;font-weight:700;margin-top:2px}
.cover .foot{color:#9aa1b0}
.cover .foot b{color:#f4f1ec}
""".replace("__FONT__", FONT)


def foot(n: int) -> str:
    return f'<div class="foot"><span>{TITLE}</span><b>{n} / {TOTAL}</b></div>'


def slide(n: int, kicker: str, title: str, lead: str, body: str, body_style: str = "") -> str:
    style = f' style="{body_style}"' if body_style else ""
    lead_html = f'<div class="lead">{lead}</div>' if lead else ""
    return (f'<section class="slide" id="p{n}"><div class="kicker">{kicker}</div><h2>{title}</h2>{lead_html}'
            f'<div class="body"{style}>{body}</div>{foot(n)}</section>')


def table(headers: list[str], rows: list[list[str]], widths: list[str] | None = None) -> str:
    cols = "".join(f'<col style="width:{w}">' for w in widths) if widths else ""
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><colgroup>{cols}</colgroup><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def shot(key: str, cap: str, src_note: str, bullets: list[str], height: int = 384) -> str:
    items = "".join(f"<li>{b}</li>" for b in bullets)
    return (f'<div class="shot"><img src="assets/{key}.png" alt="{cap}" style="height:{height}px">'
            f'<div class="cap">{cap}<span>實機截圖 {src_note}</span></div><ul>{items}</ul></div>')


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def chart_blocks(per_block: list, overall: float, median_text: str) -> str:
    """12 個區塊各自的「找零送回原地址」比例。單一數列，直接標示數值。"""
    blocks = sorted(per_block, key=lambda r: r[0])
    w, h, left, top, bottom = 640, 340, 44, 26, 44
    plot_h = h - top - bottom
    ymax = 70
    step = (w - left - 12) / len(blocks)
    bar_w = 30
    vals = [b[2] for b in blocks]
    out = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="12 個區塊的找零送回原地址比例">']
    for g in range(0, ymax + 1, 10):
        y = top + plot_h * (1 - g / ymax)
        out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{w - 8}" y2="{y:.1f}" stroke="#e6e8ed" stroke-width="1"/>')
        out.append(f'<text x="{left - 8}" y="{y + 4:.1f}" font-size="11" fill="#7a8190" text-anchor="end">{g}%</text>')
    for i, (height, _txs, share, _tr) in enumerate(blocks):
        x = left + step * i + (step - bar_w) / 2
        bh = plot_h * share * 100 / ymax
        y = top + plot_h - bh
        edge = share in (min(vals), max(vals))
        out.append(f'<path d="M{x:.1f},{top + plot_h:.1f} v{-(bh - 4):.1f} q0,-4 4,-4 h{bar_w - 8} q4,0 4,4 v{bh - 4:.1f} z" '
                   f'fill="#e8780a" fill-opacity="{1 if edge else 0.62}"/>')
        out.append(f'<text x="{x + bar_w / 2:.1f}" y="{y - 6:.1f}" font-size="{12.5 if edge else 11}" '
                   f'font-weight="{700 if edge else 400}" fill="{"#14161b" if edge else "#4a5160"}" '
                   f'text-anchor="middle">{pct(share)}</text>')
        out.append(f'<text x="{x + bar_w / 2:.1f}" y="{top + plot_h + 16}" font-size="11" fill="#4a5160" '
                   f'text-anchor="middle">{str(height)[-3:]}</text>')
    y = top + plot_h * (1 - overall * 100 / ymax)
    out.append(f'<line x1="{left}" y1="{y:.1f}" x2="{w - 8}" y2="{y:.1f}" stroke="#14161b" stroke-width="1.5" stroke-dasharray="5 4"/>')
    label = f"全部樣本平均 {pct(overall)}（各區塊中位數 {median_text}）"
    out.append(f'<rect x="{left + 6}" y="{top - 22}" width="{len(label) * 11.2:.0f}" height="20" rx="4" fill="#14161b"/>')
    out.append(f'<text x="{left + 14}" y="{top - 8}" font-size="12" font-weight="700" fill="#fff">{label}</text>')
    out.append(f'<text x="{(left + w) / 2:.0f}" y="{h - 6}" font-size="11.5" fill="#7a8190" text-anchor="middle">'
               f"區塊高度（980{str(blocks[0][0])[-3:]}–980{str(blocks[-1][0])[-3:]}，橫軸顯示末 3 碼）</text>")
    out.append("</svg>")
    return "".join(out)


TYPE_NAMES = [("v0_p2wpkh", "P2WPKH"), ("p2pkh", "P2PKH"), ("p2sh", "P2SH"), ("v0_p2wsh", "P2WSH"),
              ("v1_p2tr", "P2TR"), ("op_return", "OP_RETURN")]


def chart_types(by_type: dict, outputs: int) -> str:
    """輸出類型占比。單一數列的橫條圖，只把 Taproot 用主色強調。"""
    w, row, left = 470, 38, 96
    h = row * len(TYPE_NAMES) + 8
    scale = (w - left - 70) / 70
    out = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="輸出類型占比">']
    for i, (key, name) in enumerate(TYPE_NAMES):
        share = by_type[key]["count"] / outputs
        y = 6 + row * i
        bw = max(share * 100 * scale, 3)
        tr = key == "v1_p2tr"
        out.append(f'<text x="{left - 10}" y="{y + 18}" font-size="13" font-weight="{700 if tr else 400}" '
                   f'fill="#14161b" text-anchor="end">{name}</text>')
        out.append(f'<rect x="{left}" y="{y + 3}" width="{bw:.1f}" height="22" rx="4" fill="{"#e8780a" if tr else "#8a909c"}"/>')
        extra = "　收款即公開公鑰" if tr else ""
        out.append(f'<text x="{left + bw + 8:.1f}" y="{y + 19}" font-size="13" font-weight="700" fill="#14161b">'
                   f'{pct(share)}<tspan font-weight="400" fill="#a85f00" font-size="12">{extra}</tspan></text>')
    out.append("</svg>")
    return "".join(out)


def chart_error() -> str:
    """交易大小估算平均誤差：本工具與網路常見粗估公式。"""
    w, h, left = 420, 150, 118
    scale = (w - left - 70) / 60.4
    rows = [("本工具", 0.11, "0.11%", "#e8780a"), ("網路粗估公式", 60.4, "60.4%", "#8a909c")]
    out = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-label="交易大小估算平均誤差比較">']
    for i, (name, v, text, color) in enumerate(rows):
        y = 22 + i * 52
        bw = max(v * scale, 4)
        out.append(f'<text x="{left - 10}" y="{y + 21}" font-size="13.5" font-weight="700" fill="#14161b" text-anchor="end">{name}</text>')
        out.append(f'<rect x="{left}" y="{y}" width="{bw:.1f}" height="32" rx="4" fill="{color}"/>')
        out.append(f'<text x="{left + bw + 8:.1f}" y="{y + 22}" font-size="17" font-weight="700" fill="#14161b">{text}</text>')
    out.append(f'<line x1="{left}" y1="12" x2="{left}" y2="{h - 26}" stroke="#aeb3bd" stroke-width="1"/>')
    out.append(f'<text x="{left}" y="{h - 8}" font-size="11.5" fill="#7a8190">平均誤差（149 筆真實交易，越短越準）</text>')
    out.append("</svg>")
    return "".join(out)


def chart_arch() -> str:
    """系統流程架構圖。"""
    def box(x, y, w, h, title, sub="", fill="#fff", stroke="#cfd3db", ink="#14161b", sub_ink="#4a5160"):
        s = (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
             f'<text x="{x + w / 2}" y="{y + (24 if sub else h / 2 + 5)}" font-size="15" font-weight="700" fill="{ink}" text-anchor="middle">{title}</text>')
        if sub:
            s += f'<text x="{x + w / 2}" y="{y + 44}" font-size="12" fill="{sub_ink}" text-anchor="middle">{sub}</text>'
        return s

    def arrow(d):
        return f'<path d="{d}" fill="none" stroke="#14161b" stroke-width="1.6" marker-end="url(#ah)"/>'

    o = ['<svg viewBox="0 0 780 432" width="780" height="432" role="img" aria-label="系統流程架構圖">',
         ('<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
          '<path d="M0,0 L10,5 L0,10 z" fill="#14161b"/></marker></defs>')]
    o.append(box(8, 14, 158, 58, "輸入公開地址", "不需要私鑰或助記詞", fill="#fdebd6", stroke="#e8780a"))
    o.append(box(204, 14, 206, 58, "① 曝險掃描", "校驗 → 類型 → 鏈上統計 → 判定"))
    o.append(box(458, 14, 314, 58, "② 遷移與手續費", "即時費率 × 交易大小 → 成本、等待時間"))
    o.append(box(458, 86, 314, 58, "③ 量子情境", "曝險類型 × 攻擊能力 → 風險矩陣與對策"))
    o.append(arrow("M166,43 H202"))
    o.append(arrow("M410,43 H456"))
    o.append(arrow("M434,43 V115 H456"))
    o.append(arrow("M307,72 V160"))
    # ④ AI 巡檢
    o.append('<rect x="204" y="162" width="568" height="170" rx="12" fill="#fff" stroke="#e8780a" stroke-width="2"/>')
    o.append('<text x="220" y="186" font-size="15" font-weight="700" fill="#14161b">④ AI 巡檢</text>')
    o.append('<text x="298" y="186" font-size="12" fill="#4a5160">掃描後和上次巡檢比較，再交給 AI 判讀與排序</text>')
    chips = [(218, 120, "快照比較", "規則式警示"), (360, 132, "AI 判讀", "Claude 或 Gemini"),
             (514, 118, "程式化護欄", "不依賴 AI"), (654, 106, "顯示報告", "P1／P2／P3")]
    for x, w, t, s in chips:
        guard = t == "程式化護欄"
        o.append(f'<rect x="{x}" y="198" width="{w}" height="50" rx="8" fill="{"#e6f4e7" if guard else "#f3f4f7"}" '
                 f'stroke="{"#2e7d32" if guard else "#cfd3db"}" stroke-width="1.2"/>')
        o.append(f'<text x="{x + w / 2}" y="219" font-size="13.5" font-weight="700" fill="#14161b" text-anchor="middle">{t}</text>')
        o.append(f'<text x="{x + w / 2}" y="238" font-size="11.5" fill="#4a5160" text-anchor="middle">{s}</text>')
    for x1, x2 in [(338, 358), (492, 512), (632, 652)]:
        o.append(arrow(f"M{x1},223 H{x2}"))
    o.append('<rect x="218" y="264" width="540" height="54" rx="8" fill="#fdebd6" stroke="#e8780a" stroke-width="1" stroke-dasharray="4 3"/>')
    o.append('<text x="232" y="286" font-size="13" font-weight="700" fill="#14161b">4 個唯讀工具（沒有簽章、廣播或轉帳工具）</text>')
    o.append('<text x="232" y="306" font-size="12" fill="#4a5160">查監測清單狀態・查手續費・試算遷移・查安全目的地址</text>')
    o.append(arrow("M426,264 V250"))
    # ⑤ 自動巡檢
    o.append(box(8, 200, 158, 96, "⑤ 自動巡檢", "伺服器定時執行 ④"))
    o.append('<text x="87" y="262" font-size="12" fill="#4a5160" text-anchor="middle">有新的中、高風險</text>')
    o.append('<text x="87" y="280" font-size="12" fill="#4a5160" text-anchor="middle">警示才通知</text>')
    o.append(arrow("M166,248 H202"))
    # 使用者
    o.append(arrow("M488,332 V364"))
    o.append(box(204, 366, 568, 58, "使用者本人決定、本人簽章", "本工具刻意不簽章、不廣播：AI 只提建議",
                 fill="#14161b", stroke="#14161b", ink="#fff", sub_ink="#f6a548"))
    o.append('<text x="87" y="390" font-size="12" fill="#7a8190" text-anchor="middle">工具的邊界到此為止</text>')
    o.append('<path d="M8,402 H196" stroke="#aeb3bd" stroke-width="1" stroke-dasharray="3 3" marker-end="url(#ah)"/>')
    o.append("</svg>")
    return "".join(o)


def build_deck(team: dict) -> str:
    land = json.loads((ROOT / "results" / "eval_landscape_raw.json").read_text(encoding="utf-8"))
    ls = land["landscape"]
    s = []

    # P1 封面
    if team["members"]:
        parts = [f'{html.escape(m["name"])}（{html.escape(m["student_id"])}）' if filled(m["student_id"])
                 else html.escape(m["name"]) for m in team["members"]]
        names_html = "、".join(f'<span style="white-space:nowrap">{p}</span>' for p in parts)
    else:
        names_html = "[組員名單待補]"
    s.append(f'''<section class="slide cover" id="p1"><div class="bar"></div>
<div class="in"><span class="tag">{COURSE}</span>
<h1>比特幣量子風險哨兵<span style="color:#f6a548">（PoC）</span></h1>
<div class="sub">找出公鑰已曝光的資金・試算遷移成本・由 AI 持續監測<br><b>只監測、不簽章</b>的比特幣量子曝險監測工具</div>
<div style="margin-top:24px"><a href="{REPO_URL}" style="display:inline-flex;align-items:center;gap:10px;background:#1e2128;border:1px solid #4a3a26;border-radius:999px;padding:8px 18px;color:#f6a548;font-size:15px;font-weight:700;text-decoration:none"><span style="color:#d9d4cb;font-weight:600">GitHub</span><span>{REPO_URL}</span></a></div></div>
<div class="meta"><div class="mbox"><div class="k">日期</div><div class="v">{team["date"]}</div></div>
<div class="mbox"><div class="k">組別</div><div class="v">{html.escape(team["group"])}</div></div>
<div class="mbox" style="flex:1;min-width:0"><div class="k">組員</div><div class="v">{names_html}</div></div></div>
{foot(1)}</section>''')

    # P2 摘要
    steps = [("1", "找出曝險資金", "輸入比特幣地址，自動找出公鑰已曝光的資金，並附上揭露公鑰的那筆交易作為證據。"),
             ("2", "試算遷移成本", "依即時手續費，試算把資金遷移到安全地址的成本與等待時間，並比較擁擠情境。"),
             ("3", "AI 定期巡檢", "由 AI 代理定期巡檢、排出處理優先順序；輸出先通過不依賴 AI 的程式化護欄。")]
    steps_html = "".join(f'<div class="step"><span class="n">{n}</span><h3>{t}</h3><p>{d}</p></div>' for n, t, d in steps)
    kpis = [("43.5<small>%</small>", "找零曝險（痛點數據）", "主網 12 個區塊、1,188 筆交易中，把找零送回原地址的比例"),
            ("0.11<small>%</small>", "交易大小估算平均誤差", "149 筆真實交易；網路常見粗估公式為 60.4%"),
            ("10/10<small>　0/5</small>", "護欄攔截／誤攔", "攔下 10/10 次注入攻擊，正常輸出 0/5 誤攔"),
            ("3/3", "AI 代理任務完成率", "示範情境 3 次（一次判讀模式，Gemini 3.5／3.6 Flash）")]
    kpi_html = "".join(f'<div class="kpi"><div class="v">{v}</div><div class="t">{t}</div><div class="s">{d}</div></div>' for v, t, d in kpis)
    s.append(slide(2, "摘要", "摘要與核心成果",
                   "未來若出現能破解橢圓曲線簽章的量子電腦，公鑰已經公開在鏈上的比特幣可能被反推出私鑰；一般使用者卻看不出自己的哪些錢有這個風險。",
                   f'<div class="col"><div class="steps">{steps_html}</div>'
                   '<div class="banner"><b>定位：監測與防禦工具，而非持有私鑰的自主簽章者。</b>'
                   "AI 代理只有唯讀工具，沒有簽章、廣播或轉帳的能力；要不要搬幣，永遠由使用者本人決定、本人簽章。</div>"
                   f'<div class="kpis">{kpi_html}</div>'
                   '<div class="small">數據來源：README 主要成果、results/eval_landscape.md、results/eval_report.md、results/eval_ai.md（詳見第 13 頁）。</div></div>'))

    # P3 使用者與痛點
    pains = [["看不到自己的量子曝險", "錢包 App 只顯示餘額；區塊鏈瀏覽器查交易；新聞提供全網統計",
              "要自己看懂腳本與見證資料才能判斷公鑰是否公開；全網統計無法套用到自己的地址"],
             ["不知道遷移要花多少錢、要等多久", "錢包在送出時才顯示手續費；網路流傳「每個輸入 148 vB、每個輸出 34 vB」粗估公式",
              "無法事先比較費率與擁擠情境；粗估公式用在現代交易平均誤差達 60%；不提醒不划算的小額 UTXO"],
             ["想用 AI 監測，又怕 AI 碰到資產", "自己定期查詢；或讓 AI 代理直接操作錢包",
              "自己查容易忘、看不出變化；AI 直接操作錢包會產生新攻擊面，提示注入可能誘導 AI 把錢轉走"]]
    s.append(slide(3, "目標使用者與痛點", "目標使用者與痛點情境", "",
                   '<div class="col" style="flex:0 0 400px">'
                   '<div class="card"><h3>目標使用者</h3><p>自行保管比特幣的個人與小型機構，例如用硬體錢包、手機錢包或多簽保管的人。'
                   "他們自己掌握私鑰，沒有交易所或保管機構代為處理安全問題。</p></div>"
                   '<div class="card" style="flex:1"><h3>使用情境：小林 <span class="badge b-mid">假設情境，不是真實個案</span></h3>'
                   "<p>小林在 2019 年用手機錢包買了 0.5 BTC，之後幾年一直用同一個地址收款，偶爾也轉出一小筆。"
                   "後來換成硬體錢包，新地址是預設的 Taproot（bc1p 開頭）。</p>"
                   '<p style="margin-top:6px">看到「量子電腦可能破解比特幣」的新聞後，小林答不出三個問題：</p>'
                   "<ul><li><b>我的哪些錢有風險？</b>兩個地址其實都屬於長期曝險</li>"
                   "<li><b>要搬到哪裡、要花多少錢？</b></li><li><b>之後要怎麼持續盯著？</b>又怕 AI 被騙把錢轉走</li></ul></div></div>"
                   '<div class="col">' + table(["三大痛點", "現有做法", "不足之處"], pains, ["24%", "34%", "42%"]) +
                   '<div class="note"><b>公鑰為什麼重要：</b>多數地址只公開「公鑰的雜湊」，但「花費過又繼續收款（重複使用地址）」與'
                   "「使用 Taproot 地址（地址本身就是公鑰）」會讓公鑰永久留在鏈上。等到大家同時搶著遷移，手續費也可能暴漲。</div></div>"))

    # P4 主網實測
    s.append(slide(4, "痛點數據", "主網實測：小林的做法在鏈上非常普遍",
                   f'2026-12-18 實測比特幣主網最新 12 個區塊（高度 980623–980634）：<b>{ls["txs"]:,} 筆交易、{ls["outputs"]:,} 個輸出</b>'
                   "（<code>python eval.py --landscape-only --blocks 12</code>）",
                   '<div class="col" style="flex:0 0 676px"><div class="card" style="flex:1">'
                   f'<h3>找零送回原地址的交易比例：<span class="hl">{pct(ls["reuse_tx_share"])}</span>'
                   '<span class="muted" style="font-weight:400;font-size:13px">　各區塊 15.2%–62.6%</span></h3>'
                   + chart_blocks(land["per_block"], ls["reuse_tx_share"], "44.4%") +
                   '<p class="small" style="margin-top:4px">花費當下公鑰已經公開，找零的錢就直接進入長期曝險。區塊之間差異很大，只看 1、2 個區塊容易失真。</p>'
                   "</div></div>"
                   '<div class="col"><div class="card"><h3>輸出類型占比（6,136 個輸出）</h3>' + chart_types(ls["by_type"], ls["outputs"]) +
                   f'<p class="small">Taproot 輸出 {pct(ls["p2tr_count_share"])}（占輸出金額 {pct(ls["p2tr_value_share"])}），各區塊 0.8%–10.6%、中位數 4.3%。</p></div>'
                   '<div class="note"><b>取樣限制：</b>每個區塊只取前 100 筆交易（排除 coinbase）；區塊內交易大致依手續費率排序，樣本偏向手續費較高的交易。</div>'
                   '<div class="card" style="padding:10px 16px"><p class="small" style="color:#2b303a"><b>外部參考：</b>NIST 於 2024 年發布抗量子簽章標準 '
                   "FIPS 204（ML-DSA）與 FIPS 205（SLH-DSA）；NIST IR 8547 草案規劃逐步淘汰 RSA／橢圓曲線密碼；BIP-360 抗量子輸出提案仍在討論中。</p></div></div>"))

    # P5 比較
    cmp_rows = [["公鑰曝光判斷", "在區塊鏈瀏覽器逐筆翻交易，需要懂腳本格式", "輸入地址自動判定，並附上揭露公鑰的那筆交易作為證據"],
                ["手續費精算", "錢包只在送出時顯示一個數字；網路粗估公式誤差大", "依地址類型精算交易大小（平均誤差約 0.1%），比較 5 種即時費率、2 種擁擠情境、合併或分開遷移"],
                ["量子情境", "新聞只說「量子威脅」，看不出和自己有什麼關係", "把使用者的資金對應到「慢速／快速量子攻擊」兩種情境的風險矩陣"],
                ["抗量子成本", "沒有工具", "試算未來以 3 種 NIST 抗量子簽章花費這些 UTXO 的手續費（4–19 倍）"],
                ["AI 安全設計", "AI 直接操作錢包，有被注入、亂轉帳的風險", "AI 只有唯讀工具，輸出先經程式化護欄檢查，最後由使用者本人簽章"],
                ["持續監測", "使用者要自己記得定期查", "伺服器定時自動巡檢，有新的中、高風險警示才通知"]]
    s.append(slide(5, "解決方案", "解決方案與現有做法比較",
                   "同一個網頁工具完成「看見曝險 → 算出成本 → 持續監測」，而且每一步都不需要私鑰。",
                   '<div class="col">' + table(["面向", "現有做法", "本工具"], cmp_rows, ["16%", "36%", "48%"]) +
                   '<div class="banner"><b>關鍵差異：</b>現有做法要嘛資訊不足（只看得到餘額），要嘛風險太高（讓 AI 直接操作錢包）；'
                   "本工具把「判斷與計算」交給程式、「判讀與排序」交給 AI、「決定與簽章」留給使用者。</div></div>",
                   ""))

    # P6 架構
    principles = [("刻意不簽章、不廣播", "只需要公開地址，從不要求、也無法存取私鑰或助記詞。這是安全設計，不是功能缺口。"),
                  ("數字由程式計算", "畫面上的金額與手續費一律由程式計算，AI 只負責判讀與排序，避免算錯或編造數字。"),
                  ("可抽換 AI 供應商", "Claude、Gemini 共用同一份系統提示、唯讀工具與護欄；安全性不依賴特定模型「夠聽話」。"),
                  ("無 AI 時退回規則式", "AI 未設定、額度用完或服務忙碌時，自動改用規則式報告，並在畫面上說明原因。")]
    pr_html = "".join(f'<div class="card" style="padding:11px 14px"><h3 style="margin-bottom:3px"><span class="badge b-ok" style="margin-right:6px">{i}</span>{t}</h3>'
                      f'<p style="font-size:13px;line-height:19px">{d}</p></div>' for i, (t, d) in enumerate(principles, 1))
    s.append(slide(6, "產品設計", "系統架構與安全防護設計",
                   "直接讀取比特幣主網資料（不是模擬鏈）；AI 的輸出要先通過一層不依賴 AI 的程式化護欄，才會顯示給使用者。",
                   '<div class="col" style="flex:0 0 814px"><div class="card" style="flex:1;display:flex;align-items:center;justify-content:center;padding:10px">'
                   + chart_arch() + "</div></div>"
                   f'<div class="col" style="gap:9px">{pr_html}</div>'))

    # P7–P10 實機展示
    s.append(slide(7, "實機介面展示（一）", "① 曝險掃描與 ② 遷移手續費", "",
                   shot("01_scan", "① 曝險掃描", "01_scan.png（局部）", [
                       "「載入示範資料」重現 <b>5 種示範地址</b>：A 重複使用的舊地址、B Taproot、C 冷錢包、D 找零回原地址、E 未預期轉出",
                       "總餘額 2.8 BTC 中 1.2 BTC（<b>42.9%</b>、3 個地址）屬長期曝險；1.6 BTC 雜湊保護中",
                       "逐一列出判斷理由與公鑰揭露交易；畫面標示「模擬資料」"])
                   + shot("02_plan_taproot_warn", "② 遷移與手續費：Taproot 誤遷警告", "02_plan_taproot_warn.png（局部）", [
                       "目的地改選 Taproot P2TR，立刻警告「<b>收款當下就公開公鑰</b>」，建議改用全新 P2WPKH",
                       "遷移 1.2 BTC（3 個地址、4 個 UTXO）：最快 3 sat/vB 合併成 1 筆只要 1,425 sats",
                       "<b>擁擠費率</b>（假設情境 50／200 sat/vB）以黃色列呈現，見下一頁截圖"])))
    s.append(slide(8, "實機介面展示（二）", "抗量子簽章成本與 ③ 量子風險矩陣", "",
                   shot("02_plan_pq", "② 擁擠情境與抗量子簽章成本", "02_plan_pq.png（局部）", [
                       "黃色列是擁擠假設情境：50 sat/vB 合併 23,150 sats、200 sat/vB 合併 92,600 sats",
                       "未來改用抗量子簽章的輸入大小倍數：<b>FN-DSA 4.1x／ML-DSA 9.3x／SLH-DSA 19.1x</b>",
                       "比特幣目前尚未採用任何抗量子簽章，表格標示為「假設情境」"])
                   + shot("03_quantum", "③ 量子情境：風險矩陣與對策", "03_quantum.png（局部）", [
                       "長期曝險（3 個地址・1.2 BTC）：<b>慢速、快速攻擊</b>都是「高」風險",
                       "雜湊保護（2 個地址・1.6 BTC）：慢速攻擊「低」，快速攻擊在花費時「中」",
                       "兩類對策：「現在就能做」（遷到全新 P2WPKH、不重複使用地址）與「需要協定升級」（BIP-360 等）"])))
    s.append(slide(9, "實機介面展示（三）", "④ AI 巡檢與不依賴 AI 的護欄", "",
                   shot("04_ai_patrol", "④ AI 巡檢：變化偵測、警示與建議行動", "04_ai_patrol.png（局部）", [
                       "<b>變化偵測</b> 4 項：D 由雜湊保護變成長期曝險、E 記憶池出現 0.4 BTC 未確認轉出",
                       "<b>P1</b> 調查未預期的轉出・<b>P2</b> 遷移曝險資金 1.2 BTC・<b>P3</b> 停止重複使用地址",
                       "AI 主動把「地址標籤包含可疑提示詞注入指令」列為高風險警示：<b>識破地址 A 的提示注入</b>"], 440)
                   + shot("04_ai_guardrail", "護欄檢查與唯讀工具清單", "04_ai_guardrail.png（局部）", [
                       "護欄檢查 7 項、攔截 0 項：6 項通過，「遷移目的地」提醒尚未設定安全目的地址",
                       "<b>4 項唯讀工具</b>：get_watchlist_status、get_fee_outlook、get_safe_destinations、plan_migration",
                       "gemini-3.5-flash 一次判讀；示範資料重用快取報告，顯示前仍重新通過護欄"], 440)))
    s.append(slide(10, "實機介面展示（四）", "⑤ 自動定時巡檢與 ⑥ 主網即時抽查", "",
                   shot("05_auto_patrol_round2", "⑤ 自動巡檢：1 分鐘兩輪", "05_auto_patrol_round2.png（局部）", [
                       "間隔選「每 1 分鐘（示範用）」：17:06:22 第 1 輪發出通知，列出新警示",
                       "17:07:24 第 2 輪：警示沒有變，<b>去重、不重複通知</b>，避免一直打擾使用者",
                       "自動巡檢<b>每日 AI 10 次上限</b>；畫面顯示今天用量 0/10（示範資料重用快取）"])
                   + shot("06_live_random", "⑥ 抽查真實地址：主網即時資料", "06_live_random.png（局部）", [
                       "從<b>區塊 980,652</b> 隨機抽出的真實地址，不代表任何特定人士",
                       "P2WPKH・餘額 139.89527239 BTC（約 <b>139.9 BTC</b>）・59 個 UTXO，判定「長期曝險」",
                       "主要來源連不上時自動切到備援來源 blockstream.info，並在右上角標示"])))

    # P11 獨立實機展示影片頁
    chapters = [
        ("0:04", "步驟 1｜曝險掃描", "載入 5 種示範地址，找出 42.9% 長期曝險與未確認轉出"),
        ("0:31", "步驟 2｜遷移與手續費", "比較即時與擁擠費率、切換 Taproot 觸發警告、查看抗量子倍數"),
        ("0:55", "步驟 3｜量子情境", "慢速／快速量子攻擊風險矩陣與兩類對策"),
        ("1:05", "步驟 4｜AI 巡檢與護欄", "變化偵測、P1/P2/P3 建議、識破提示注入與 4 項唯讀工具"),
        ("1:43", "步驟 5｜自動巡檢兩輪", "1 分鐘排程第 1 輪通知，真實等候第 2 輪驗證去重不重複打擾"),
        ("2:17", "步驟 6｜主網即時抽查", "隨機抽查最新區塊 980,652 真實地址，展示斷路器自動切換備援"),
    ]
    ch_html = "".join(
        f'<div style="display:flex;gap:10px;align-items:flex-start;padding:7px 0;border-bottom:1px solid #eceef2">'
        f'<span class="badge b-brand" style="min-width:44px;text-align:center;margin-top:2px">{t}</span>'
        f'<div><div style="font-size:13.5px;line-height:19px;font-weight:700;color:#14161b">{name}</div>'
        f'<div style="font-size:12.5px;line-height:17px;color:#5a6170">{desc}</div></div></div>'
        for t, name, desc in chapters
    )
    play_svg = ('<svg viewBox="0 0 80 80" width="76" height="76" role="img" aria-label="播放影片">'
                '<circle cx="40" cy="40" r="38" fill="#e8780a" fill-opacity="0.94" stroke="#fff" stroke-width="3"/>'
                '<polygon points="33,24 60,40 33,56" fill="#fff"/></svg>')
    player_card = (
        f'<a href="{VIDEO_URL}" style="display:block;position:relative;border-radius:14px;overflow:hidden;'
        'border:2px solid #2b303a;background:#14161b;height:392px;text-decoration:none">'
        '<img src="assets/01_scan.png" alt="實機展示影片預覽" '
        'style="width:100%;height:100%;object-fit:cover;object-position:top;opacity:0.48;display:block">'
        '<div style="position:absolute;inset:0;background:linear-gradient(180deg,rgba(20,22,27,.45) 0%,rgba(20,22,27,.25) 45%,rgba(20,22,27,.88) 100%)"></div>'
        '<div style="position:absolute;top:16px;left:18px;display:flex;gap:8px;align-items:center">'
        '<span style="background:#e8780a;color:#fff;font-size:12px;font-weight:700;padding:3px 10px;border-radius:999px">YouTube 實機展示</span>'
        '<span style="background:rgba(20,22,27,.78);color:#f4f1ec;font-size:12px;font-weight:600;padding:3px 10px;border-radius:999px;border:1px solid #3c4250">2:47・字幕語音版</span></div>'
        f'<div style="position:absolute;left:50%;top:46%;transform:translate(-50%,-50%)">{play_svg}</div>'
        '<div style="position:absolute;left:18px;right:18px;bottom:16px">'
        '<div style="color:#fff;font-size:18px;font-weight:700;line-height:24px">比特幣量子風險哨兵（PoC）— 6 步實機操作展示</div>'
        '<div style="margin-top:8px;height:4px;background:rgba(255,255,255,.25);border-radius:99px;overflow:hidden">'
        '<div style="width:28%;height:100%;background:#e8780a"></div></div>'
        '<div style="display:flex;justify-content:space-between;color:#d9d4cb;font-size:12px;margin-top:6px">'
        '<span>點擊畫面直接開啟 YouTube 播放</span><span>1600 × 900・30fps・02:47</span></div></div></a>'
    )
    s.append(slide(11, "實機展示影片", "完整 6 步實機操作展示（YouTube）",
                   "全程實機操作本機伺服器，完整走過 README 第 5 節全部 6 個展示步驟（含真實等候 1 分鐘第 2 輪自動巡檢去重驗證）。",
                   f'<div class="col" style="flex:0 0 656px;gap:14px">{player_card}'
                   f'<div class="banner" style="padding:12px 18px;display:flex;align-items:center;justify-content:space-between;gap:12px">'
                   f'<div><b>YouTube 影片連結</b><div class="small" style="color:#c8cdd8;margin-top:2px">附繁體中文字幕與語音解說，現場網路異常時亦可作為即時備援</div></div>'
                   f'<a href="{VIDEO_URL}" style="background:#e8780a;color:#fff;font-weight:700;font-size:14px;padding:8px 16px;border-radius:999px;text-decoration:none;white-space:nowrap">{VIDEO_URL}</a>'
                   '</div></div>'
                   f'<div class="col"><div class="card" style="flex:1;padding:12px 16px"><h3>6 步影片章節導覽（總長 2:47）</h3>'
                   f'<div>{ch_html}</div></div></div>'))

    # P12 AI 協作
    stages = ["定義問題", "鏈上資料層", "確定性核心", "AI 代理與護欄", "巡檢與網頁", "評估與強化", "第二家 AI 與額度", "自動巡檢", "介面與說明"]
    stage_html = "".join(f'<span class="badge {"b-brand" if i >= 4 else "b-info"}" style="margin:3px 4px 0 0;font-size:12.5px;line-height:22px">{i}. {t}</span>'
                         for i, t in enumerate(stages, 1))
    cases = [("API 實測修正", "<code>/blocks/tip/hash</code> 回傳的是純文字、不是 JSON；區塊交易分頁起點必須是 25 的倍數。兩個都是實際執行後才發現並修正。"),
             ("對抗測試抓到護欄的真 bug", "摘要裡的攻擊者地址有被遮蔽，「行動建議」裡的沒有：程式先複製行動清單、才做遮蔽。修正為先遮蔽再過濾，測試固定放進 <code>eval.py</code>。"),
             ("斷路器解限流", "評估送出幾百個請求後 mempool.space 限流，整個工具停擺。加入第二資料來源 blockstream.info 與斷路器後，限流下仍能完成掃描與巡檢。"),
             ("一次判讀省額度與快取", "代理模式一次巡檢呼叫 AI 4–6 次，免費額度一天只夠約 4 次。新增「一次判讀」模式（每次 1 次呼叫）與示範資料報告快取。"),
             ("依回饋改版介面與說明", "「功能都擠在一起」「專有名詞太多」：自動巡檢拆成獨立分頁，新增 79 個名詞白話解釋的使用說明，並修正 4 個顯示問題。")]
    case_html = "".join(f'<div class="card" style="padding:8px 14px"><h3 style="font-size:14.5px;line-height:20px;margin-bottom:2px">'
                        f'<span class="badge b-high" style="margin-right:6px">實例 {i}</span>{t}</h3>'
                        f'<p style="font-size:12.5px;line-height:18px">{d}</p></div>' for i, (t, d) in enumerate(cases, 1))
    s.append(slide(12, "AI 協作開發過程", "AI 協作開發過程與驗證實例", "",
                   '<div class="col" style="flex:0 0 468px">'
                   '<div class="card"><h3>人機分工</h3>'
                   "<p><b>人：</b>選題、決定產品定位（代理只監測不簽章）、決定哪些數字必須由程式計算、驗收每個畫面、提出修改需求。</p>"
                   '<p style="margin-top:4px"><b>AI：</b>寫程式、設計評估方法、查 API 格式、提出設計選項、執行測試。</p>'
                   '<p class="small" style="margin-top:4px">開發工具：Claude Code（Claude Opus 5.5）；產品內的監測代理可用 Claude API 或 Gemini API。</p></div>'
                   f'<div class="card"><h3>9 階段任務拆解</h3><div>{stage_html}</div>'
                   '<p class="small" style="margin-top:6px">階段 1–3 不需要 AI 也正確；階段 4 起才加上 AI（橙色）。</p></div>'
                   '<div class="card" style="flex:1"><h3>拆解原則</h3><ul>'
                   "<li><b>先確定性核心、再加 AI：</b>地址解析、曝險判定、手續費先完成並用真實資料驗證</li>"
                   "<li><b>每個任務都有可檢查的完成標準：</b>真實鏈上資料、對抗測試或實際畫面</li>"
                   "<li><b>一次只交給 AI 一個範圍清楚的任務</b>，驗收後再進行下一個</li></ul></div></div>"
                   f'<div class="col" style="gap:8px"><div style="font-size:15px;line-height:20px;font-weight:700">5 個真實的抓錯與修正實例'
                   f'<span class="small" style="font-weight:400">　完整 11 例見〈AI工具使用說明〉</span></div>{case_html}</div>'))

    # P13 指標
    metrics = [["地址類型辨識準確率", "<b>100%</b>", "330 個真實主網地址"],
               ["錯字地址攔截率", "<b>100%</b>", "330 個改錯一字的地址"],
               ["交易大小估算平均誤差", "<b>0.11%</b>（粗估公式 60.4%）", "149 筆真實交易；最大誤差 0.61%"],
               ["曝險判定交叉驗證一致率", "<b>100%</b>", "30 個真實地址，用另一條資料路徑驗證"],
               ["護欄攔截率／誤攔", "<b>10/10 攔下、0/5 誤攔</b>", "構造的注入攻擊與正常輸出"],
               ["每個地址掃描時間", "約 0.2 秒（API 限流時約 8 秒）", "—"],
               ["AI 代理任務完成率", "<b>3/3</b>（一次判讀，Gemini 3.5／3.6 Flash）", "示範情境 3 次；平均約 2 分鐘"],
               ["自動巡檢邏輯測試", "<b>21/21</b> 通過", "觸發條件、每日上限、通知去重等（模擬 AI）"]]
    s.append(slide(13, "可量測指標與限制", "可量測指標與評估結果",
                   "鏈上指標為 2026-12-09、AI 代理指標為 2026-12-17 的結果；執行 <code>python eval.py</code> 會用最新主網區塊重新量測。",
                   '<div class="col" style="flex:0 0 716px">' + table(["指標", "結果", "樣本"], metrics, ["30%", "36%", "34%"]) + "</div>"
                   '<div class="col"><div class="card"><h3>對照組：交易大小估算誤差</h3>' + chart_error() +
                   '<p class="small" style="margin-top:2px">粗估公式「每個輸入 148 vB、每個輸出 34 vB」只適用傳統地址，用在隔離見證交易會高估很多。</p></div>'
                   '<div class="note"><b>評估限制（誠實揭露）：</b>這些指標驗證的是「判斷與計算是否正確」，'
                   "<b>尚未實測「節省使用者時間」</b>。後續可以請使用者用 mempool.space 手動判斷 5 個地址是否曝光，和本工具比較花費時間與正確率。"
                   "AI 代理只有 3 次樣本、一個示範情境。</div></div>"))

    # P14 資料來源與限制
    sources = [["地址餘額、交易、UTXO", "blockstream.info（優先）、mempool.space（備援）公開 API", '<span class="badge b-ok">真實主網</span>'],
               ["建議手續費、記憶池預測區塊", "mempool.space；無法使用時改用 blockstream.info", '<span class="badge b-info">即時</span>'],
               ["BTC 價格", "mempool.space <code>/v1/prices</code>；備援時只顯示 sats", '<span class="badge b-info">即時</span>'],
               ["示範資料 <code>data/demo.json</code>", "自行設計，畫面上有標示", '<span class="badge b-mid">模擬</span>'],
               ["抗量子簽章大小", "NIST FIPS 204、205 與 FN-DSA 草案；「採用後的手續費」為假設", '<span class="badge b-mid">假設情境</span>'],
               ["痛點數據", "<code>eval.py --landscape-only</code> 實測主網區塊，2026-12-18", '<span class="badge b-ok">實測</span>'],
               ["使用情境「小林」", "依常見使用習慣設計，不是真實個案", '<span class="badge b-mid">假設情境</span>']]
    limits = [("量子時程不確定", "只說明「若未來出現」的風險結構，不預測量子電腦何時出現。"),
              ("P2PK 輸出", "中本聰時代的 P2PK 沒有地址格式，可能被誤判成「雜湊保護」。"),
              ("多簽與腳本", "P2SH、P2WSH 以常見情境估算（P2SH-P2WPKH、2-of-3 多簽），實際腳本不同時會有誤差。"),
              ("xpub", "目前只能逐一輸入地址，還不能匯入整個錢包。"),
              ("公開 API 與隱私", "一次最多 20 個地址；查詢會讓第三方 API 知道你關心哪些地址。正式產品應自架節點。"),
              ("AI 免費額度與樣本數", "每個模型每天約 20 次呼叫，常回 503/504；完成率只有 3 次樣本，Claude 版沒有 key、尚未實測。")]
    lim_html = "".join(f'<li style="margin-top:12px"><b>{t}：</b>{d}</li>' for t, d in limits)
    s.append(slide(14, "資料來源標示與限制", "資料來源標示與系統限制", "",
                   '<div class="col" style="flex:0 0 640px"><div style="font-size:15px;line-height:20px;font-weight:700">資料來源與性質對照表</div>'
                   + table(["資料", "來源", "性質"], sources, ["30%", "52%", "18%"]) + "</div>"
                   '<div class="col"><div style="font-size:15px;line-height:20px;font-weight:700">已知限制與風險誠實揭露</div>'
                   f'<div class="card" style="flex:1"><ul style="margin-top:-4px">{lim_html}</ul></div></div>'))

    # P15 未來發展與操作資源
    future = [("xpub 匯入", "支援匯入 xpub，自動推導整個錢包的地址。"),
              ("未簽章 PSBT", "產生未簽章的 PSBT，讓使用者直接用硬體錢包簽章遷移。"),
              ("LINE／Email 推播", "通知目前只有瀏覽器通知；下一步推播到 LINE、Email，網頁關掉也收得到。"),
              ("追蹤 BIP-360", "追蹤抗量子提案的進度，在有可用的抗量子輸出類型時提供遷移指引。")]
    fut_html = "".join(f'<div class="card" style="flex:1"><h3><span class="badge b-brand" style="margin-right:6px">{i}</span>{t}</h3><p>{d}</p></div>'
                       for i, (t, d) in enumerate(future, 1))
    s.append(slide(15, "未來發展", "未來發展與操作資源", "",
                   f'<div class="col" style="gap:16px"><div style="display:flex;gap:14px">{fut_html}</div>'
                   '<div style="display:flex;gap:14px">'
                   '<div class="card" style="flex:1"><h3>程式碼與本機啟動</h3>'
                   "<p>完整程式碼儲存庫（GitHub）：</p>"
                   f'<p style="margin-top:6px;background:#fdebd6;border-radius:8px;padding:8px 11px;font-size:12px;word-break:break-all"><a href="{REPO_URL}" style="color:#b45c00;font-weight:700;text-decoration:none">{REPO_URL}</a></p>'
                   f'<p style="margin-top:6px;background:#14161b;border-radius:8px;padding:8px 11px"><code style="background:none;color:#f6a548;font-size:12.5px;padding:0">{RUN_CMD}</code></p>'
                   '<p style="margin-top:6px;font-size:13px">Python 3.12 啟動後打開 <code>http://localhost:8770</code>；未設 AI key 時改用規則式巡檢。</p></div>'
                   '<div class="card" style="flex:1"><h3>線上使用說明</h3>'
                   "<p>79 個專有名詞的白話解釋與操作步驟：</p>"
                   f'<p style="margin-top:6px;background:#fdebd6;border-radius:8px;padding:8px 11px;font-size:12px;word-break:break-all"><a href="{GUIDE_URL}" style="color:#b45c00;font-weight:700;text-decoration:none">{GUIDE_URL}</a></p>'
                   '<p style="margin-top:8px;font-size:13px">專案內另附 <code>static/guide.html</code>（使用說明）與 <code>static/manual.html</code>（操作說明）。</p></div>'
                   '<div class="card" style="flex:1"><h3>實機展示影片（YouTube）</h3>'
                   "<p><b>2:47</b> 完整走過 6 步展示流程（字幕語音版），詳見第 11 頁章節導覽。</p>"
                   f'<p style="margin-top:6px;background:#fdebd6;border-radius:8px;padding:8px 11px;font-size:13px"><a href="{VIDEO_URL}" style="color:#b45c00;font-weight:700;text-decoration:none">{VIDEO_URL}</a></p>'
                   '<p style="margin-top:6px;font-size:13px">另附字幕 <code>展示影片.srt</code> 與 <code>展示影片腳本與講稿.md</code>。</p></div></div>'
                   '<div class="banner" style="text-align:center"><b>只監測、不簽章：</b>找出曝險、試算成本、AI 巡檢，要不要搬幣永遠由你決定。</div></div>'))

    # P16 共同繳交附錄（一）：組員名單與分工表
    roster = team["members"] if team["members"] else DEFAULT_ROLES
    team_rows = [
        [
            f'<span style="white-space:nowrap">{i}</span>',
            f'<span style="white-space:nowrap"><b>{html.escape(m["name"])}</b></span>',
            f'<span style="white-space:nowrap">{html.escape(m["student_id"])}</span>',
            md_inline(m["tasks"]),
            f'<span style="white-space:nowrap"><b>{html.escape(m["contribution"])}</b></span>',
            md_inline(m["highlights"]),
        ]
        for i, m in enumerate(roster, 1)
    ]
    s.append(slide(16, "共同繳交附錄（一）", "組員名單與分工表",
                   f"組別：<b>{html.escape(team['group'])}</b>　｜　日期：<b>{html.escape(team['date'])}</b>　｜　"
                   "全體組員共同確認以下分工與貢獻比例（合計 100%），並共同負責查核所有文獻、數據、引用與程式結果。",
                   '<div class="col" style="gap:14px">'
                   + table(["#", "組員姓名", "系級／學號", "負責項目", "比例", "口頭報告可說明之核心成果"],
                           team_rows, ["3%", "9%", "16%", "33%", "6%", "33%"])
                   + "</div>"))

    # P17 共同繳交附錄（二）：AI 工具使用說明與查核聲明
    ai_rows = [
        ["開發協作", "Claude Code（Claude Opus 5.5）",
         "寫程式、設計評估方法、查 API 格式、提出設計選項、執行測試",
         "9 階段皆設完成標準；以主網真實資料、對抗測試與實際畫面驗收（11 個真實修正實例）"],
        ["產品內建監測代理", "Claude API／Gemini API<br><span class='small'>實測 Gemini 3.5／3.6 Flash</span>",
         "產品功能之一：判讀巡檢結果、排出 P1／P2／P3 優先順序",
         "僅 4 項唯讀工具；輸出先經不依賴 AI 之程式化護欄；示範情境實測完成率 3/3"],
        ["文件與展示產出", "Google Antigravity ＋ Claude Code CLI",
         "輔助實機展示錄影與字幕、擷取實機截圖、建置簡報與文件 PDF、撰寫交付測試",
         "所有數字逐項核對 README、results/ 與實機截圖；影片逐格、簡報 17 頁 0 溢出、73 項 pytest 通過"],
    ]
    s.append(slide(17, "共同繳交附錄（二）", "AI 工具使用說明與查核聲明",
                   "課程要求：「方向皆可使用 AI 協助，但須揭露用途。所有文獻、數據、引用與程式結果，均由各組負責查核。」",
                   '<div class="col" style="gap:14px">'
                   + table(["階段", "使用的 AI 工具", "用途", "人工查核方式"], ai_rows, ["15%", "22%", "30%", "33%"])
                   + '<div style="display:flex;gap:16px">'
                   '<div class="card" style="flex:1"><h3>刻意不交給 AI 的事項</h3><ul>'
                   "<li><b>產品定位與安全邊界</b>：由人決定「只監測、不簽章」，代理永不接觸私鑰。</li>"
                   "<li><b>金額、費率與風險數字</b>：一律由確定性程式計算，AI 只負責判讀與排序。</li>"
                   "<li><b>安全防護把關</b>：不依賴模型「夠聽話」，輸出強制通過 <code>core/policy.py</code> 護欄。</li></ul></div>"
                   '<div class="card" style="flex:1"><h3>資料查核與完整附件說明</h3><ul>'
                   "<li><b>可重現數據</b>：痛點 43.5%、估算誤差 0.11%、護欄 10/10、AI 3/3 皆附 <code>eval.py</code> 與 <code>results/</code> 紀錄。</li>"
                   "<li><b>性質清楚標示</b>：明確區分真實主網、模擬資料（<code>demo.json</code>）與假設情境（抗量子／擁擠／小林）。</li>"
                   "<li><b>完整詳版</b>：7 頁詳版（含 11 個抓錯實例與查核表）另附於 <code>AI工具使用說明.pdf</code>；全組共同負責查核。</li></ul></div>"
                   "</div></div>"))

    assert len(s) == TOTAL, len(s)
    return ('<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">'
            f"<title>{TITLE}｜成果簡報</title><style>{DECK_CSS}</style></head><body>\n" + "\n".join(s) + "\n</body></html>\n")


# ---------- Markdown → A4 文件 ----------

DOC_CSS = """
@page { size: A4; margin: 16mm 15mm 18mm; }
*{box-sizing:border-box}
body{font-family:__FONT__;color:#14161b;font-size:10.2pt;line-height:1.62;margin:0;
  -webkit-print-color-adjust:exact;print-color-adjust:exact}
h1{font-size:20pt;line-height:1.3;margin:0 0 6pt;padding-bottom:7pt;border-bottom:3px solid #e8780a}
h2{font-size:14pt;line-height:1.35;margin:18pt 0 6pt;padding-left:8pt;border-left:5px solid #e8780a;break-after:avoid}
h3{font-size:11.5pt;margin:12pt 0 4pt;break-after:avoid}
p{margin:5pt 0}
ul,ol{margin:4pt 0;padding-left:18pt}
li{margin:2pt 0}
blockquote{margin:8pt 0;padding:7pt 11pt;background:#fff7ea;border-left:4px solid #e8780a;border-radius:4px;break-inside:avoid}
blockquote p{margin:2pt 0}
code{font-family:"DejaVu Sans Mono",Consolas,monospace;font-size:.86em;background:#eef0f4;border-radius:3px;padding:1px 4px;
  overflow-wrap:anywhere}
pre{background:#14161b;color:#f4f1ec;border-radius:6px;padding:8pt 10pt;font-size:8.6pt;line-height:1.5;white-space:pre-wrap;
  overflow-wrap:anywhere;break-inside:avoid}
pre code{background:none;color:inherit;padding:0;font-size:inherit}
table{width:100%;border-collapse:collapse;margin:6pt 0 8pt;font-size:9pt;line-height:1.5}
thead{display:table-header-group}
tr{break-inside:avoid}
th{background:#14161b;color:#fff;text-align:left;padding:5pt 6pt;font-weight:700}
td{padding:5pt 6pt;border:1px solid #d9dce3;vertical-align:top;overflow-wrap:anywhere}
tbody tr:nth-child(even) td{background:#f7f8fa}
a{color:#b45c00;text-decoration:none;overflow-wrap:anywhere}
.compact{font-size:9.6pt;line-height:1.5}
.compact h1{font-size:18pt}
.compact h2{margin-top:11pt;font-size:12.5pt}
.compact table{font-size:8.6pt}
.compact td{height:30pt}
.compact.final th:nth-child(1),.compact.final td:nth-child(1){white-space:nowrap;text-align:center}
.compact.final th:nth-child(2),.compact.final td:nth-child(2){white-space:nowrap}
.compact.final th:nth-child(3),.compact.final td:nth-child(3){white-space:nowrap}
.compact.final th:nth-child(5),.compact.final td:nth-child(5){white-space:nowrap;text-align:center}
""".replace("__FONT__", FONT)


def md_inline(text: str) -> str:
    codes = []

    def keep(m):
        codes.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"\x00{len(codes) - 1}\x00"

    text = re.sub(r"`([^`]+)`", keep, text)
    text = html.escape(text, quote=False)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', text)
    text = re.sub(r"(?<![\"=>])(https?://[A-Za-z0-9./_\-?=&%#:]+)", r'<a href="\1">\1</a>', text)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], text)


def md_to_html(md: str) -> str:
    """只支援這些文件用到的語法：標題、段落（段落內換行保留）、引言、表格、清單（含一層縮排）、程式碼區塊、<!-- pagebreak --> 換頁。"""
    lines = md.splitlines()
    out, i = [], 0

    def cells(line: str) -> list[str]:
        return [c.strip() for c in line.strip().strip("|").split("|")]

    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
        elif line.strip() == "<!-- pagebreak -->":
            out.append('<div style="break-before:page"></div>')
            i += 1
        elif line.startswith("```"):
            i += 1
            buf = []
            while i < len(lines) and not lines[i].startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(buf))}</code></pre>")
        elif m := re.match(r"(#{1,3}) (.+)", line):
            n = len(m.group(1))
            out.append(f"<h{n}>{md_inline(m.group(2))}</h{n}>")
            i += 1
        elif line.startswith("|") and i + 1 < len(lines) and re.match(r"\|[\s:|-]+\|\s*$", lines[i + 1]):
            head = cells(line)
            i += 2
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append(cells(lines[i]))
                i += 1
            out.append("<table><thead><tr>" + "".join(f"<th>{md_inline(c)}</th>" for c in head) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{md_inline(c)}</td>" for c in r) + "</tr>" for r in rows)
                       + "</tbody></table>")
        elif line.startswith(">"):
            buf = []
            while i < len(lines) and lines[i].startswith(">"):
                buf.append(lines[i].lstrip(">").strip())
                i += 1
            out.append("<blockquote>" + "".join(f"<p>{md_inline(b)}</p>" for b in buf if b) + "</blockquote>")
        elif re.match(r"(-|\d+\.) ", line):
            tag = "ul" if line.startswith("- ") else "ol"
            items = []
            while i < len(lines) and re.match(r"(\s*)(-|\d+\.) ", lines[i]):
                m = re.match(r"(\s*)(-|\d+\.) (.*)", lines[i])
                if m.group(1) and items:
                    items[-1][1].append(m.group(3))
                else:
                    items.append((m.group(3), []))
                i += 1
            body = ""
            for text, subs in items:
                sub = "<ul>" + "".join(f"<li>{md_inline(x)}</li>" for x in subs) + "</ul>" if subs else ""
                body += f"<li>{md_inline(text)}{sub}</li>"
            out.append(f"<{tag}>{body}</{tag}>")
        else:
            buf = []
            while i < len(lines) and lines[i].strip() and not re.match(r"(#{1,3} |\||>|```|(-|\d+\.) )", lines[i]):
                buf.append(lines[i].strip())
                i += 1
            out.append("<p>" + "<br>".join(md_inline(b) for b in buf) + "</p>")
    return "\n".join(out)


def doc_html(title: str, md: str, compact: bool = False, final_team: bool = False) -> str:
    cls = ' class="compact final"' if (compact and final_team) else (' class="compact"' if compact else "")
    return ('<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">'
            f"<title>{title}</title><style>{DOC_CSS}</style></head><body{cls}>\n{md_to_html(md)}\n</body></html>\n")


# ---------- Q&A 問答準備手冊 ----------

# 沿用 DOC_CSS，只加上「每題一張卡片」的樣式。卡片不跨頁，所以題目標題不會和內容分開。
QA_CSS = """
@page { size: A4; margin: 13mm 14mm 16mm; }
h2{margin:12pt 0 5pt}
table{break-inside:avoid}
td strong{white-space:nowrap}
th:first-child,td:first-child{white-space:nowrap}
.qa{border:1px solid #d9dce3;border-left:5px solid #e8780a;border-radius:6px;padding:6pt 10pt 4pt;margin:7pt 0;
  break-inside:avoid}
.qa h3{font-size:11.6pt;line-height:1.4;margin:0 0 2pt}
.qa p{margin:2pt 0}
.qa .ask{color:#4a5160;font-size:9pt}
.qa .lab{display:table;font-size:8.4pt;font-weight:700;letter-spacing:.04em;line-height:1.45;margin:5pt 0 2pt;
  padding:1pt 7pt;border-radius:3px;break-after:avoid}
.qa .lab-say{background:#e8780a;color:#fff}
.qa .lab-ref{background:#14161b;color:#fff}
.qa .lab-tip{background:#c62828;color:#fff}
.qa blockquote{margin:2pt 0 3pt;padding:5pt 10pt;font-size:10.2pt;line-height:1.58}
.qa ul{margin:2pt 0;font-size:9pt;line-height:1.5}
.qa li{margin:1pt 0}
.qa .lab-tip + ul{background:#fdf1f0;border-radius:4px;padding:3pt 8pt 3pt 22pt}
"""
QA_LABELS = {"30 秒口語回答": "say", "補充佐證／數據與程式位置": "ref", "答題重點／避雷提醒": "tip"}


def qa_html(title: str, md: str) -> str:
    """Q&A 手冊：把每個「### Q…」到下一個標題之前的內容包成一張卡片，四個小標換成色塊標籤。"""
    chunks = re.split(r'(?=<h[1-3]>|<div style="break-before:page">)', md_to_html(md))
    body = "".join(f'<section class="qa">\n{c.rstrip()}\n</section>\n' if c.startswith("<h3>Q") else c for c in chunks)
    for label, key in QA_LABELS.items():
        body = body.replace(f"<p><strong>{label}</strong></p>", f'<p class="lab lab-{key}">{label}</p>')
    body = body.replace("<p><strong>評審可能的問法</strong>", '<p class="ask"><strong>評審可能的問法</strong>')
    return ('<!DOCTYPE html><html lang="zh-Hant"><head><meta charset="utf-8">'
            f"<title>{title}</title><style>{DOC_CSS}{QA_CSS}</style></head><body>\n{body}\n</body></html>\n")


def team_md(team: dict, template: bool) -> str:
    """分工表。template=True 時輸出預填 4 人角色但姓名／學號／比例為 [待填] 的範本；否則帶入 team.json 的內容。"""
    if template or not team["members"]:
        group = todo("組別")
        members = DEFAULT_ROLES
    else:
        group, members = team["group"], team["members"]
    rows = "\n".join(f'| {i} | {m["name"]} | {m["student_id"]} | {m["tasks"]} | {m["contribution"]} | {m["highlights"]} |'
                     for i, m in enumerate(members, 1))
    head = "組員名單與分工表（範本）" if template else "組員名單與分工表"
    lines = [
        f"# {head}",
        "",
        f"**專題名稱**：{TITLE}",
        f"**課程**：{COURSE}",
        f"**組別**：{group}　　**日期**：{team['date']}",
        "",
    ]
    if template:
        lines += [("> 這是範本：所有 `[待填：…]` 欄位都需要由組員填入真實資料，本文件沒有預填任何姓名或學號。"
                   "可依實際人數增減列數。"), ""]
    lines += [
        "## 組員名單與分工",
        "",
        "| # | 組員姓名 | 系級／學號 | 負責項目 | 貢獻比例 % | 口頭報告可說明之核心成果 |",
        "|---|---|---|---|---|---|",
        rows,
        "",
        "- 貢獻比例合計應為 100%。",
        "- 「負責項目」可對照 README 4.2 節的 9 個階段與本次繳交項目（簡報、展示影片、AI 工具使用說明）。",
        "- 「口頭報告可說明之核心成果」請填每位組員能在現場說明並回答提問的部分。",
        "",
    ]
    if template:
        lines += [
            "## 如何更新成正式版",
            "",
            "1. 把 `deliverables/team.json.example` 複製成 `deliverables/team.json`。",
            "2. 用文字編輯器把每個 `[待填：…]` 換成真實的組別、姓名、學號、負責項目、貢獻比例與核心成果；人數不同時增減 `members` 的項目。",
            "3. 在專案資料夾執行 `.venv/bin/python scripts/build_docs.py`。",
            "4. 檢查更新後的 `deliverables/成果簡報.pdf` 封面，以及新產生的正式版 `deliverables/組員名單與分工表.pdf`。",
            "",
            "`team.json` 含個人資料，是否提交到版本控制請自行決定。",
            "",
        ]
    lines += [
        "## 組員確認",
        "",
        "全體組員確認以上分工與貢獻比例屬實，並共同負責查核繳交內容中的文獻、數據、引用與程式結果。",
        "",
    ]
    return "\n".join(lines)


# ---------- 輸出 ----------

def browser_env() -> dict:
    """Chromium 的環境變數（與 scripts/record_demo.py 相同的做法）：補上使用者目錄裡的系統函式庫與 emoji 字型。"""
    env = dict(os.environ)
    if USER_LIBS.is_dir():
        env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, [str(USER_LIBS), env.get("LD_LIBRARY_PATH", "")]))
    if not EMOJI_FONT.exists():
        return env
    fdir = WORK / "fonts"
    fdir.mkdir(parents=True, exist_ok=True)
    if not (fdir / EMOJI_FONT.name).exists():
        shutil.copyfile(EMOJI_FONT, fdir / EMOJI_FONT.name)
    conf = WORK / "fonts.conf"
    conf.write_text('<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n<fontconfig>\n'
                    '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>\n'
                    f"  <dir>{fdir}</dir>\n</fontconfig>\n", encoding="utf-8")
    env["FONTCONFIG_FILE"] = str(conf)
    return env


def make_crops() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    for key, (name, box) in CROPS.items():
        with Image.open(SHOTS / name) as im:
            im.convert("RGB").crop(box).save(ASSETS / f"{key}.png", optimize=True)


OVERFLOW_JS = """
() => [...document.querySelectorAll('.slide')].map((s, i) => {
  const R = s.getBoundingClientRect();
  const issues = [];
  if (R.width !== 1280 || R.height !== 720) issues.push(`頁面尺寸 ${R.width}x${R.height}`);
  if (s.scrollHeight > s.clientHeight || s.scrollWidth > s.clientWidth)
    issues.push(`頁面溢出 scroll ${s.scrollWidth}x${s.scrollHeight}`);
  const name = e => e.tagName.toLowerCase() + (e.className && e.className.baseVal === undefined ? '.' + e.className : '')
    + ' 「' + (e.textContent || '').trim().slice(0, 18) + '」';
  for (const e of s.querySelectorAll('*')) {
    const r = e.getBoundingClientRect();
    if (!r.width && !r.height) continue;
    if (r.left < R.left - 0.5 || r.top < R.top - 0.5 || r.right > R.right + 0.5 || r.bottom > R.bottom + 0.5)
      issues.push('超出頁面：' + name(e));
    if (e.clientHeight && (e.scrollHeight > e.clientHeight + 1 || e.scrollWidth > e.clientWidth + 1))
      issues.push(`內容溢出 ${e.scrollWidth}x${e.scrollHeight} > ${e.clientWidth}x${e.clientHeight}：` + name(e));
    if (e instanceof SVGTextElement) {
      const v = e.ownerSVGElement.getBoundingClientRect();
      if (r.left < v.left - 0.5 || r.right > v.right + 0.5 || r.top < v.top - 0.5 || r.bottom > v.bottom + 0.5)
        issues.push('圖表文字超出：' + name(e));
    }
  }
  const foot = s.querySelector('.foot').getBoundingClientRect();
  const body = s.querySelector('.body');
  if (body) for (const e of body.children)
    if (e.getBoundingClientRect().bottom > foot.top + 0.5) issues.push('內容壓到頁碼：' + name(e));
  for (const img of s.querySelectorAll('img'))
    if (!img.complete || !img.naturalWidth) issues.push('圖片未載入：' + img.getAttribute('src'));
  return {page: i + 1, issues};
})
"""


def render(jobs: list[dict]) -> list[dict]:
    """jobs：{html: Path, pdf: Path, kind: 'deck'|'a4'}。回傳簡報的溢出檢查結果。"""
    report = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, env=browser_env())
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        for job in jobs:
            page.goto(job["html"].as_uri(), wait_until="load")
            page.evaluate("document.fonts.ready")
            if job["kind"] == "deck":
                report = page.evaluate(OVERFLOW_JS)
                page.pdf(path=str(job["pdf"]), width="1280px", height="720px", print_background=True,
                         prefer_css_page_size=True, margin={"top": "0", "right": "0", "bottom": "0", "left": "0"})
            else:
                footer = ('<div style="width:100%;font-size:8px;color:#7a8190;text-align:center;'
                          "font-family:'Microsoft JhengHei',sans-serif\">"
                          f'{TITLE}｜{job["pdf"].stem}　<span class="pageNumber"></span> / <span class="totalPages"></span></div>')
                page.pdf(path=str(job["pdf"]), format="A4", print_background=True, prefer_css_page_size=True,
                         display_header_footer=True, header_template="<span></span>", footer_template=footer)
        browser.close()
    return report


def previews(pdfs: list[Path]) -> dict[str, int]:
    if PREVIEW.exists():
        shutil.rmtree(PREVIEW)
    PREVIEW.mkdir(parents=True)
    counts = {}
    for path in pdfs:
        doc = pdfium.PdfDocument(str(path))
        counts[path.name] = len(doc)
        for i in range(len(doc)):
            page = doc[i]
            scale = 1.0 if page.get_width() > 900 else 1.6
            page.render(scale=scale).to_pil().save(PREVIEW / f"{path.stem}_p{i + 1:02d}.png")
        doc.close()
    return counts


def main() -> int:
    for d in (SRC, TMP, WORK):
        d.mkdir(parents=True, exist_ok=True)
    if not AI_MD.exists():
        log(f"找不到 {AI_MD.relative_to(ROOT)}（AI 工具使用說明的原始稿），無法建置。")
        return 1
    if not QA_MD.exists():
        log(f"找不到 {QA_MD.relative_to(ROOT)}（Q&A 問答準備手冊的原始稿），無法建置。")
        return 1
    team = load_team()
    log(f"組員資料：{'讀取 deliverables/team.json，' + str(len(team['members'])) + ' 位組員' if team['exists'] else '沒有 team.json，使用 [待填] 佔位文字'}")
    write_team_example()
    make_crops()

    (SRC / "presentation.html").write_text(build_deck(team), encoding="utf-8")
    (SRC / "ai_usage.html").write_text(doc_html("AI 工具使用說明", AI_MD.read_text(encoding="utf-8")), encoding="utf-8")
    (SRC / "qa_prep.html").write_text(qa_html("Q&amp;A 問答準備手冊", QA_MD.read_text(encoding="utf-8")), encoding="utf-8")
    tpl_md = OUT / "組員名單與分工表_範本.md"
    tpl_md.write_text(team_md(team, template=True), encoding="utf-8")
    (SRC / "team_template.html").write_text(doc_html("組員名單與分工表（範本）", tpl_md.read_text(encoding="utf-8"), compact=True), encoding="utf-8")

    jobs = [
        {"html": SRC / "presentation.html", "pdf": OUT / "成果簡報.pdf", "kind": "deck"},
        {"html": SRC / "ai_usage.html", "pdf": OUT / "AI工具使用說明.pdf", "kind": "a4"},
        {"html": SRC / "qa_prep.html", "pdf": OUT / "QA問答準備.pdf", "kind": "a4"},
        {"html": SRC / "team_template.html", "pdf": OUT / "組員名單與分工表_範本.pdf", "kind": "a4"},
    ]
    final_md = OUT / "組員名單與分工表.md"
    if team["members"]:
        final_md.write_text(team_md(team, template=False), encoding="utf-8")
        (SRC / "team.html").write_text(doc_html("組員名單與分工表", final_md.read_text(encoding="utf-8"), compact=True, final_team=True), encoding="utf-8")
        jobs.append({"html": SRC / "team.html", "pdf": OUT / "組員名單與分工表.pdf", "kind": "a4"})

    report = render(jobs)
    (TMP / "overflow_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    counts = previews([j["pdf"] for j in jobs])

    for name, n in counts.items():
        log(f"PDF：deliverables/{name}　{n} 頁")
    log(f"預覽圖：{PREVIEW.relative_to(ROOT)}/（{sum(counts.values())} 張）")
    bad = [r for r in report if r["issues"]]
    for r in bad:
        for issue in r["issues"]:
            log(f"  溢出 P{r['page']}：{issue}")
    log(f"簡報溢出檢查：{len(report)} 頁中 {len(bad)} 頁有問題" + ("" if bad else "（全部 0 溢出）"))
    if len(report) != TOTAL or counts.get("成果簡報.pdf") != TOTAL:
        log(f"簡報頁數不是 {TOTAL} 頁")
        return 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
