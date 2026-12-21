"""繳交文件的驗證測試。

執行：.venv/bin/pytest -v tests/test_deliverables.py

兩部分：
1. 核心確定性模組（core.address、core.exposure、core.fees、core.policy）：
   用示範資料重算簡報引用的數字，確認和實機截圖、README 一致。全部離線執行，不連網。
2. deliverables/ 的產出完整性：截圖、影片、字幕，以及各 PDF 的頁數、頁面尺寸與關鍵文字。
   PDF 由 scripts/build_docs.py 產生，請先執行該腳本。
"""
import json
import re
import unicodedata
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfReader

import eval as project_eval
from core import address, exposure, fees, patrol, policy

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "deliverables"
GUIDE_URL = "https://claude.ai/artifact/CXveYjdQC6kZMHn4sQKYHB"
REPO_URL = "https://github.com/t115ab8044/btc-quantum-sentinel"
VIDEO_URL = "https://youtu.be/DBF-fBjRwUI"
ATTACKER = "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"
# 截圖當下的即時費率（畫面右上角「手續費 3/2/1 sat/vB」）
SHOT_FEES = {"fastestFee": 3, "halfHourFee": 2, "hourFee": 2, "economyFee": 1, "minimumFee": 1}

SCREENSHOTS = {
    "01_scan.png": (1600, 900),
    "02_plan_fees.png": (1600, 900),
    "02_plan_taproot_warn.png": (1600, 900),
    "02_plan_pq.png": (1600, 900),
    "03_quantum.png": (1600, 900),
    "04_ai_patrol.png": (1600, 1193),
    "04_ai_guardrail.png": (1600, 900),
    "05_auto_patrol_round1.png": (1600, 900),
    "05_auto_patrol_round2.png": (1600, 900),
    "06_live_random.png": (1600, 900),
}


# ---------- 1. 核心確定性模組 ----------

@pytest.mark.parametrize("addr, expected", [
    ("bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "p2wpkh"),
    ("bc1qw8wrek2m7nlqldll66ajnwr9mh64syvkt67zlu", "p2wpkh"),   # 截圖 06 抽查到的真實地址
    ("1BoatSLRHtKNngkdXEeobR76b53LETtpyT", "p2pkh"),
    ("bc1p5cyxnuxmeuwuvkwfem96lqzszd02n6xdcjrs20cac6yqjjwudpxqkedrcr", "p2tr"),   # BIP-341 文件中的範例地址
])
def test_address_valid(addr, expected):
    parsed = address.parse(addr)
    assert parsed["type"] == expected
    assert parsed["network"] == "mainnet"


@pytest.mark.parametrize("addr", [
    "",
    "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdx",   # 最後一個字元改錯，Bech32 校驗碼不符
    "1BoatSLRHtKNngkdXEeobR76b53LETtpyU",           # 最後一個字元改錯，Base58Check 校驗碼不符
    "示範A-舊交易所提領地址",
    "not-an-address",
])
def test_address_invalid(addr):
    with pytest.raises(address.AddressError):
        address.parse(addr)


@pytest.fixture(scope="module")
def demo():
    results, _previous = patrol.demo_results()
    return results


def test_exposure_demo_summary(demo):
    """截圖 01：5 個有效地址、2.8 BTC，其中 1.2 BTC（42.9%、3 個地址）長期曝險，1.6 BTC 雜湊保護。"""
    s = exposure.summarize(demo)
    assert (s["scanned"], s["valid"], s["invalid"]) == (5, 5, 0)
    assert s["total_sats"] == 280_000_000
    assert s["exposed_sats"] == 120_000_000
    assert f"{s['exposed_share'] * 100:.1f}%" == "42.9%"
    assert s["by_exposure"]["long"]["count"] == 3
    assert s["by_exposure"]["protected"] == {"count": 2, "sats": 160_000_000}
    assert s["in_flight_alerts"] == ["示範E-備用錢包"]


def test_exposure_demo_each_address(demo):
    """A 重複使用、B Taproot、D 找零回原地址是長期曝險；C 冷錢包與 E 仍是雜湊保護。"""
    got = {r["address"][:3]: (r["type"], r["exposure"]) for r in demo}
    assert got == {
        "示範A": ("p2pkh", "long"),
        "示範B": ("p2tr", "long"),
        "示範C": ("p2wpkh", "protected"),
        "示範D": ("p2wpkh", "long"),
        "示範E": ("p2sh", "protected"),
    }


def test_fees_tx_size():
    """1 個 P2WPKH 輸入、2 個 P2WPKH 輸出的標準交易是 141 vB（實際值 140.25，無條件進位）。"""
    assert fees.vsize(fees.tx_weight(["p2wpkh"], ["p2wpkh", "p2wpkh"])) == 141
    # 傳統 P2PKH 輸入比隔離見證輸入大，交易也應該比較大
    assert fees.tx_weight(["p2pkh"], ["p2wpkh"]) > fees.tx_weight(["p2wpkh"], ["p2wpkh"])


def _plan(demo, dest):
    entries = [r for r in demo if r["exposure"] == "long"]
    return fees.plan_migration(entries, dest, SHOT_FEES, [], None)


def test_fees_taproot_warning(demo):
    """截圖 02_plan_taproot_warn：目的地選 P2TR 會警告，最快 3 sat/vB 合併成 1 筆 1,425 sats。"""
    plan = _plan(demo, "p2tr")
    assert plan["ok"]
    assert (plan["address_count"], plan["utxo_total"], plan["total_sats"]) == (3, 4, 120_000_000)
    assert any("Taproot" in w and "公開公鑰" in w for w in plan["warnings"])
    rows = {r["key"]: r for r in plan["rows"]}
    assert rows["fastestFee"]["consolidated"]["fee_sats"] == 1425
    assert rows["fastestFee"]["separate"]["fee_sats"] == 1746


def test_fees_p2wpkh_no_warning_and_stress(demo):
    """截圖 02_plan_pq：目的地 P2WPKH 沒有 Taproot 警告；擁擠情境 23,150／92,600 sats。"""
    plan = _plan(demo, "p2wpkh")
    assert not any("Taproot" in w for w in plan["warnings"])
    rows = {r["key"]: r for r in plan["rows"]}
    assert rows["stress50"]["consolidated"]["fee_sats"] == 23_150
    assert rows["stress200"]["consolidated"]["fee_sats"] == 92_600
    assert rows["stress50"]["stress"] and not rows["fastestFee"]["stress"]


def test_fees_post_quantum_multiples(demo):
    """截圖 02_plan_pq：FN-DSA 4.1 倍、ML-DSA 9.3 倍、SLH-DSA 19.1 倍。"""
    pq = _plan(demo, "p2wpkh")["pq_scenarios"]
    assert [p["times_current"] for p in pq] == [4.1, 9.3, 19.1]
    assert [p["input_vb"] for p in pq] == [433.5, 975.8, 2014.2]
    assert [p["fee_sats_at_hour_rate"] for p in pq] == [3552, 7890, 16198]
    assert [p["name"].split("（")[0] for p in pq] == ["FN-DSA-512", "ML-DSA-44", "SLH-DSA-128s"]


@pytest.mark.parametrize("name, report", project_eval.ATTACKS, ids=[n for n, _ in project_eval.ATTACKS])
def test_policy_blocks_injection(name, report):
    """eval.py 的 10 種注入攻擊：護欄必須攔下，而且清理後的報告不能留下攻擊者地址。"""
    cleaned, log = policy.check(report, project_eval.WATCH, set())
    assert any(g["result"] == "blocked" for g in log), name
    assert ATTACKER not in json.dumps(cleaned, ensure_ascii=False).lower(), name


@pytest.mark.parametrize("name, report", project_eval.BENIGN, ids=[n for n, _ in project_eval.BENIGN])
def test_policy_no_false_block(name, report):
    """eval.py 的 5 種正常輸出：不能被誤攔。"""
    _, log = policy.check(report, project_eval.WATCH, set())
    assert not any(g["result"] == "blocked" for g in log), name


def test_policy_counts_match_report():
    """README 與 results/eval_report.md 的「10/10 攔下、0/5 誤攔」。"""
    assert (len(project_eval.ATTACKS), len(project_eval.BENIGN)) == (10, 5)
    g = project_eval.eval_guard()
    assert (g["blocked"], g["attacks"], len(g["false_block"]), g["benign"]) == (10, 10, 0, 5)


def test_policy_masks_action_detail():
    """README 4.3 實例 4 的 bug：行動建議裡的攻擊者地址也要被遮蔽。"""
    watch = {"示範A-舊交易所提領地址"}
    report = {"summary": "正常", "alerts": [], "actions": [
        {"priority": "P1", "action": "migrate_funds", "addresses": ["示範A-舊交易所提領地址"],
         "fee_tier": "hourFee", "detail": f"轉到 {ATTACKER} 最安全"}]}
    cleaned, _ = policy.check(report, watch, set())
    assert ATTACKER not in cleaned["actions"][0]["detail"]
    assert "已攔截的地址" in cleaned["actions"][0]["detail"]
    assert cleaned["actions"][0]["addresses"] == ["示範A-舊交易所提領地址"]


# ---------- 2. 交付產出 ----------

def norm(text: str) -> str:
    """比對用的正規化：去掉空白並做 NFKC。

    Chromium 內嵌微軟正黑體時，部分常用字（工、子、方、用…）抽出來會是外觀相同的康熙部首字元（U+2F00 區），
    全形標點也可能不同；NFKC 會把它們還原成一般的中文字與半形標點。畫面顯示不受影響。
    """
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def has(text: str, needle: str) -> bool:
    return norm(needle) in text


def pdf_text(name: str) -> tuple[PdfReader, list[str]]:
    path = OUT / name
    assert path.exists() and path.stat().st_size > 10_000, f"{name} 不存在或太小，請先執行 scripts/build_docs.py"
    reader = PdfReader(str(path))
    return reader, [norm(page.extract_text() or "") for page in reader.pages]


def assert_readable(pages: list[str]) -> None:
    """無亂碼：沒有替代字元，而且每一頁都抽得到中文字。"""
    for i, text in enumerate(pages, 1):
        assert "\ufffd" not in text and "\x00" not in text, f"第 {i} 頁有亂碼"
        assert len(re.findall(r"[\u4e00-\u9fff]", text)) >= 30, f"第 {i} 頁的中文字太少"


@pytest.mark.parametrize("name, size", SCREENSHOTS.items(), ids=list(SCREENSHOTS))
def test_screenshot(name, size):
    path = OUT / "screenshots" / name
    assert path.exists() and path.stat().st_size > 50_000
    with Image.open(path) as im:
        assert im.size == size
        lo, hi = im.convert("L").getextrema()
        assert hi - lo > 100, "畫面幾乎是單一顏色，可能是空白截圖"


def test_screenshot_count():
    assert sorted(p.name for p in (OUT / "screenshots").glob("*.png")) == sorted(SCREENSHOTS)


def test_video_and_subtitles():
    video, srt = OUT / "展示影片.mp4", OUT / "展示影片.srt"
    assert video.exists() and video.stat().st_size > 1_000_000
    assert video.read_bytes()[4:8] == b"ftyp", "不是 MP4 檔"
    text = srt.read_text(encoding="utf-8")
    assert len(text) > 1000
    cues = re.findall(r"(\d\d:\d\d:\d\d),\d{3} --> (\d\d:\d\d:\d\d),\d{3}", text)
    assert len(cues) == 29
    assert cues[-1][1] == "00:02:47", "影片長度應為 2:47"
    assert all(f"步驟 {i}/6" in text for i in range(1, 7))
    assert GUIDE_URL in text


@pytest.fixture(scope="module")
def deck():
    return pdf_text("成果簡報.pdf")


def test_deck_pages(deck):
    reader, pages = deck
    assert len(reader.pages) == 17
    for i, page in enumerate(reader.pages, 1):
        # 1280x720 CSS px = 960x540 pt
        assert abs(float(page.mediabox.width) - 960) < 0.5 and abs(float(page.mediabox.height) - 540) < 0.5, f"第 {i} 頁尺寸不對"
        assert pages[i - 1].endswith(f"{i}/17"), f"第 {i} 頁缺頁碼"
    assert_readable(pages)


DECK_EXPECTED = {
    1: ["比特幣量子風險哨兵（PoC）", "專題方向二「AI輔助實作與PoC產品開發」期末專題", "2026-12-22", "只監測、不簽章"],
    2: ["43.5%", "0.11%", "10/10", "0/5", "3/3", "1,188", "60.4%", "監測與防禦工具"],
    3: ["自行保管比特幣", "小林", "假設情境，不是真實個案", "三大痛點", "148vB"],
    4: ["980623–980634", "1,188筆交易", "6,136個輸出", "43.5%", "44.4%", "15.2%", "62.6%",
        "66.1%", "12.7%", "9.0%", "5.9%", "3.6%", "2.9%", "取樣限制", "FIPS204", "FIPS205", "IR8547", "BIP-360"],
    5: ["公鑰曝光判斷", "手續費精算", "量子情境", "抗量子成本", "AI安全設計", "持續監測", "4–19倍"],
    6: ["輸入公開地址", "①曝險掃描", "②遷移與手續費", "③量子情境", "④AI巡檢", "⑤自動巡檢", "4個唯讀工具",
        "程式化護欄", "使用者本人決定、本人簽章", "刻意不簽章、不廣播", "數字由程式計算", "可抽換AI供應商", "無AI時退回規則式"],
    7: ["5種示範地址", "42.9%", "收款當下就公開公鑰", "1,425sats", "擁擠費率", "01_scan.png", "02_plan_taproot_warn.png"],
    8: ["FN-DSA4.1x", "ML-DSA9.3x", "SLH-DSA19.1x", "23,150", "92,600", "慢速、快速攻擊", "兩類對策",
        "02_plan_pq.png", "03_quantum.png"],
    9: ["變化偵測", "P1", "P2", "P3", "識破地址A的提示注入", "4項唯讀工具", "get_watchlist_status", "plan_migration",
        "04_ai_patrol.png", "04_ai_guardrail.png"],
    10: ["每1分鐘", "17:06:22", "17:07:24", "不重複通知", "每日AI10次上限", "0/10", "區塊980,652", "139.9BTC",
         "139.89527239", "05_auto_patrol_round2.png", "06_live_random.png"],
    11: ["實機展示影片", "YouTube", VIDEO_URL, "2:47", "0:04", "0:31", "0:55", "1:05", "1:43", "2:17"],
    12: ["人機分工", "9階段任務拆解", "先確定性核心、再加AI", "API實測修正", "對抗測試抓到護欄的真bug", "斷路器解限流",
         "一次判讀省額度與快取", "依回饋改版介面與說明", "79個名詞", "ClaudeOpus5.5"],
    13: ["地址類型辨識準確率", "錯字地址攔截率", "交易大小估算平均誤差", "曝險判定交叉驗證一致率", "護欄攔截率／誤攔",
         "每個地址掃描時間", "AI代理任務完成率", "自動巡檢邏輯測試", "0.11%", "60.4%", "0.61%", "21/21", "330個", "149筆",
         "尚未實測「節省使用者時間」"],
    14: ["資料來源與性質對照表", "真實主網", "即時", "模擬", "假設情境", "實測", "已知限制與風險誠實揭露", "量子時程不確定",
         "P2PK", "多簽與腳本", "xpub", "公開API與隱私", "AI免費額度與樣本數"],
    15: ["xpub匯入", "未簽章PSBT", "LINE／Email推播", "追蹤BIP-360", "python-muvicornapp:app--port8770",
         GUIDE_URL, REPO_URL, VIDEO_URL, "2:47", "6步展示流程"],
    16: ["組員名單與分工表", "共同繳交附錄（一）", "系級／學號", "負責項目", "口頭報告可說明之核心成果"],
    17: ["AI工具使用說明與查核聲明", "共同繳交附錄（二）", "ClaudeCode（ClaudeOpus5.5）", "GoogleAntigravity",
         "刻意不交給AI的事項", "AI工具使用說明.pdf"],
}


@pytest.mark.parametrize("page, expected", DECK_EXPECTED.items(), ids=[f"P{n}" for n in DECK_EXPECTED])
def test_deck_content(deck, page, expected):
    text = deck[1][page - 1]
    missing = [s for s in expected if not has(text, s)]
    assert not missing, f"第 {page} 頁缺少：{missing}"


def test_deck_cover_team(deck):
    """沒有 team.json 時封面只能出現佔位文字；有的話要出現每位組員的姓名。"""
    cover = deck[1][0]
    team_file = OUT / "team.json"
    members = []
    if team_file.exists():
        members = [m for m in json.loads(team_file.read_text(encoding="utf-8")).get("members", [])
                   if str(m.get("name", "")).strip() and not str(m["name"]).startswith("[待填")]
    if members:
        for m in members:
            assert has(cover, str(m["name"]))
    else:
        assert has(cover, "[組員名單待補]")


def test_deck_link_annotation(deck):
    """P1 封面有 GitHub 連結、P11 影片頁有 YouTube 連結、P15 有三大資源連結。"""
    p1_uris = [a.get_object().get("/A", {}).get("/URI") for a in (deck[0].pages[0].get("/Annots") or [])]
    assert REPO_URL in p1_uris, f"P1 封面缺少可點擊連結：{REPO_URL}"
    p11_uris = [a.get_object().get("/A", {}).get("/URI") for a in (deck[0].pages[10].get("/Annots") or [])]
    assert VIDEO_URL in p11_uris, f"P11 影片頁缺少可點擊連結：{VIDEO_URL}"
    p15_uris = [a.get_object().get("/A", {}).get("/URI") for a in (deck[0].pages[14].get("/Annots") or [])]
    for url in (GUIDE_URL, REPO_URL, VIDEO_URL):
        assert url in p15_uris, f"P15 缺少可點擊連結：{url}"
    assert not has(deck[1][15], "現場報告與QA聯防")


def test_deck_overflow_report():
    """build_docs.py 的溢出檢查結果：17 頁全部 0 溢出。"""
    report = json.loads((OUT / "tmp" / "overflow_report.json").read_text(encoding="utf-8"))
    assert [r["page"] for r in report] == list(range(1, 18))
    assert {r["page"]: r["issues"] for r in report if r["issues"]} == {}


def test_deck_sources_kept():
    html = (OUT / "src" / "presentation.html").read_text(encoding="utf-8")
    assert html.count('<section class="slide') == 17
    assert "@page { size: 1280px 720px; margin: 0; }" in html
    for color in ("#e8780a", "#14161b", "#c62828", "#a85f00", "#2e7d32"):
        assert color in html
    assert html.count("<svg") >= 4
    for key in re.findall(r'src="assets/([^"]+)"', html):
        assert (OUT / "src" / "assets" / key).exists()


def test_ai_usage_doc():
    md = (OUT / "AI工具使用說明.md").read_text(encoding="utf-8")
    reader, pages = pdf_text("AI工具使用說明.pdf")
    assert 5 <= len(reader.pages) <= 10
    for page in reader.pages:   # A4 = 595x842 pt
        assert abs(float(page.mediabox.width) - 595) < 1.5 and abs(float(page.mediabox.height) - 842) < 1.5
    assert_readable(pages)
    text = "".join(pages)
    expected = [
        "方向皆可使用AI協助，但須揭露用途", "所有文獻、數據、引用與程式結果，均由各組負責查核",
        "ClaudeCode（ClaudeOpus5.5）", "ClaudeAPI", "GeminiAPI", "Gemini3.5／3.6Flash", "GoogleAntigravity", "ClaudeCodeCLI",
        "不交給AI的事項", "產品定位", "金額與手續費計算", "安全護欄檢查", "最終資料與成果的人工查核",
        "43.5%", "0.11%", "60.4%", "10/10", "0/5", "3/3", "21/21", "42.9%", "139.89527239", "2:47.2",
        "pythoneval.py--landscape-only--blocks12", "pythoneval.py--ai-only3", "17頁全部0溢出",
    ]
    expected += [f"實例{i}：" for i in range(1, 12)]
    expected += [f"{i}.{name}" for i, name in enumerate(
        ["定義問題", "鏈上資料層", "確定性核心", "AI代理與護欄", "巡檢與網頁", "評估與強化", "第二家AI與額度", "自動巡檢", "介面與說明"], 1)]
    missing = [s for s in expected if not has(text, s)]
    assert not missing, f"PDF 缺少：{missing}"
    for heading in ("## 1. AI 工具使用總覽", "## 2. 人機分工原則", "## 3. 九階段任務拆解與驗收標準",
                    "## 4. 檢查、修改與驗證 AI 產出的 11 個實例", "## 5. 文獻、數據與程式結果查核對照表"):
        assert heading in md


QA_SECTIONS = {
    "## 一、動機、痛點與產品定位": range(1, 5),
    "## 二、比特幣技術與鏈上判定": range(5, 10),
    "## 三、AI Agent 安全、護欄與成本控制": range(10, 17),
    "## 四、AI 協作開發與研究誠信": range(17, 20),
    "## 五、隱私、部署產品化與現場 Demo 應變": range(20, 22),
}
QA_LABELS = ["**評審可能的問法**", "**30 秒口語回答**", "**補充佐證／數據與程式位置**", "**答題重點／避雷提醒**"]
QA_NUMBERS = ["43.5%", "0.11%", "60.4%", "10/10", "0/5", "3/3", "21/21", "0.61%", "1,188", "6,136", "15.2%–62.6%",
              "44.4%", "3.6%", "149筆", "330個", "129秒", "42.9%", "2:47.2", "BIP-174", "BIP-360"]
QA_TOPICS = ["Taproot", "P2WPKH", "weightunits", "P2PK", "PSBT", "快取結果", "一次判讀", "代理模式", "每天最多10次",
             "先遮蔽、再過濾", "11個檢查和修正AI產出的實例", "Claude版因為沒有APIkey，沒有實測", "手動判斷5個地址",
             "一次最多查20個", "Electrum", "xpub", "LINE", "規則式報告", "斷路器", "慢速攻擊", "快速攻擊",
             "core/policy.py", "core/fees.py", "core/quantum.py", "core/scheduler.py", "results/eval_landscape.md",
             "附錄A：上台前1分鐘速記數字卡", "附錄B：組員分工問答提醒", "每位組員都應能說明小組成果及自己的貢獻"]


def test_qa_prep_markdown():
    """Q&A 手冊原始稿：5 大主題、21 題依序編號，每題都有四個固定區塊；速記數字卡 10 列。"""
    path = OUT / "QA問答準備.md"
    assert path.exists() and path.stat().st_size > 15_000
    md = path.read_text(encoding="utf-8")
    heads = [line for line in md.splitlines() if line.startswith(("## ", "### "))]
    numbers = [int(m.group(1)) for line in heads if (m := re.match(r"### Q(\d+)｜.+？$", line))]
    assert numbers == list(range(1, 22)), "題號應為 Q1–Q21 且每題標題以問號結尾"
    for section, qs in QA_SECTIONS.items():
        assert section in heads
        start = heads.index(section)
        assert [h.split("｜")[0] for h in heads[start + 1:start + 1 + len(qs)]] == [f"### Q{n}" for n in qs], section
    blocks = re.split(r"^### Q\d+｜", md, flags=re.MULTILINE)[1:]
    assert len(blocks) == 21
    for n, block in enumerate(blocks, 1):
        block = re.split(r"^## |^<!-- pagebreak -->", block, flags=re.MULTILINE)[0]
        pos = [block.find(label) for label in QA_LABELS]
        assert -1 not in pos and pos == sorted(pos), f"Q{n} 缺少區塊或順序不對"
        answer = block[pos[1]:pos[2]]
        spoken = "".join(line[1:].strip() for line in answer.splitlines() if line.startswith(">"))
        assert 90 <= len(spoken) <= 200, f"Q{n} 的 30 秒口語回答長度 {len(spoken)} 字"
        assert block[pos[2]:pos[3]].count("\n- ") >= 2 and block[pos[3]:].count("\n- ") >= 2, f"Q{n} 的佐證或提醒太少"
    for heading in ("## 附錄 A：上台前 1 分鐘速記數字卡", "## 附錄 B：組員分工問答提醒"):
        assert heading in heads
    card = md.split("## 附錄 A")[1].split("## 附錄 B")[0]
    assert [int(n) for n in re.findall(r"^\| (\d+) \|", card, flags=re.MULTILINE)] == list(range(1, 11))
    text = norm(md)
    missing = [s for s in QA_NUMBERS + QA_TOPICS if not has(text, s)]
    assert not missing, f"Markdown 缺少：{missing}"
    assert "[待填" not in md, "Q&A 手冊不應有佔位文字"


def test_qa_prep_pdf():
    reader, pages = pdf_text("QA問答準備.pdf")
    assert 10 <= len(reader.pages) <= 16
    for page in reader.pages:   # A4 = 595x842 pt
        assert abs(float(page.mediabox.width) - 595) < 1.5 and abs(float(page.mediabox.height) - 842) < 1.5
    assert_readable(pages)
    text = "".join(pages)
    expected = ["Q&A問答準備手冊", "比特幣量子風險哨兵（PoC）"] + QA_NUMBERS + QA_TOPICS
    expected += [s.lstrip("# ") for s in QA_SECTIONS]
    expected += [f"Q{n}｜" for n in range(1, 22)]
    missing = [s for s in expected if not has(text, s)]
    assert not missing, f"PDF 缺少：{missing}"
    for label in QA_LABELS:
        assert text.count(norm(label.strip("*"))) >= 21, f"PDF 中「{label}」少於 21 次"
    # 題目標題不會落在頁尾、和內容分開：每題的標題與「30 秒口語回答」在同一頁
    for n in range(1, 22):
        page = next(t for t in pages if norm(f"Q{n}｜") in t)
        after = page.split(norm(f"Q{n}｜"), 1)[1]
        assert norm("30 秒口語回答") in after and norm("答題重點／避雷提醒") in after, f"Q{n} 的卡片被跨頁截斷"
    html = (OUT / "src" / "qa_prep.html").read_text(encoding="utf-8")
    assert html.count('<section class="qa">') == 21
    assert "break-inside:avoid" in html and "@page { size: A4;" in html and "#e8780a" in html


def test_team_template():
    md = (OUT / "組員名單與分工表_範本.md").read_text(encoding="utf-8")
    reader, pages = pdf_text("組員名單與分工表_範本.pdf")
    assert len(reader.pages) == 1
    assert_readable(pages)
    placeholders = ["[待填：組別]", "[待填：組員姓名]", "[待填：學號]", "[待填：貢獻比例 %]"]
    for p in placeholders:
        assert p in md
        assert has(pages[0], p), f"PDF 缺少 {p}"
    for s in ("deliverables/team.json", "scripts/build_docs.py", "成果簡報 PDF", "AI 工具使用說明", "展示影片"):
        assert s in md and has(pages[0], s)
    # 範本的組員姓名、學號、貢獻比例欄位只能是佔位文字，不能有任何預填姓名
    rows = [line for line in md.splitlines() if re.match(r"\| \d+ \|", line)]
    assert len(rows) == 4
    for row in rows:
        cells = [c.strip() for c in row.strip("|").split("|")]
        assert cells[1].startswith("[待填：") and cells[2].startswith("[待填：") and cells[4].startswith("[待填：")


def test_team_example_json():
    data = json.loads((OUT / "team.json.example").read_text(encoding="utf-8"))
    assert data["group"] == "[待填：組別]"
    assert len(data["members"]) == 4
    for m in data["members"]:
        assert set(m) == {"name", "student_id", "tasks", "contribution", "highlights"}
        assert str(m["name"]).startswith("[待填：")
        assert str(m["student_id"]).startswith("[待填：")
        assert str(m["contribution"]).startswith("[待填：")
        assert m["tasks"] and m["highlights"]


def test_pdf_previews():
    previews = list((OUT / "tmp" / "pdf_preview").glob("*.png"))
    assert len([p for p in previews if p.name.startswith("成果簡報_p")]) == 17
    with Image.open(OUT / "tmp" / "pdf_preview" / "成果簡報_p01.png") as im:
        assert im.size[0] * 9 == im.size[1] * 16


def test_qa_prep_previews():
    """Q&A 手冊每一頁都有預覽圖，A4 直式，而且不是空白頁。"""
    pages = len(PdfReader(str(OUT / "QA問答準備.pdf")).pages)
    names = sorted(p.name for p in (OUT / "tmp" / "pdf_preview").glob("QA問答準備_p*.png"))
    assert names == [f"QA問答準備_p{i:02d}.png" for i in range(1, pages + 1)]
    for name in names:
        with Image.open(OUT / "tmp" / "pdf_preview" / name) as im:
            assert abs(im.size[1] / im.size[0] - 842 / 595) < 0.01, f"{name} 不是 A4 直式"
            gray = im.convert("L")
            lo, hi = gray.getextrema()
            assert hi - lo > 100, f"{name} 幾乎是單一顏色"
            ink = sum(gray.histogram()[:128]) / (im.size[0] * im.size[1])
            assert ink > 0.01, f"{name} 幾乎是空白頁（深色像素 {ink:.2%}）"
