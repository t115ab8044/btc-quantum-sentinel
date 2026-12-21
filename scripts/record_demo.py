"""錄製「比特幣量子風險哨兵」展示影片（README 第 5 節的 6 步展示流程）。

執行：.venv/bin/python scripts/record_demo.py

產出（都在 deliverables/）：
- screenshots/*.png        10 張不含字幕的乾淨實機截圖
- 展示影片.mp4             帶繁體中文字幕，H.264 / 1600x900 / 30fps
- 展示影片.srt             對應實際影片時間軸的字幕檔
- 展示影片腳本與講稿.md    對應實際時間軸的分鏡表與口播講稿

不修改任何核心程式碼。只在「啟動伺服器的這個行程」裡做兩件與錄影環境有關的設定：
1. 把 esplora 斷路器的冷卻時間拉長（見 SERVER_LAUNCH），避免錄影中途重新嘗試連不上的主機而卡住畫面。
2. 用暫時的 fontconfig 設定讓 Chromium 找得到 emoji 字型（畫面中的 🔔 📖 🔒）；
   沒有 root 權限的環境，Chromium 缺的系統函式庫改從 ~/.cache/playwright-userlibs 載入。
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import imageio_ffmpeg
from playwright.sync_api import TimeoutError as PwTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "deliverables"
SHOTS = OUT / "screenshots"
WORK = OUT / "tmp" / "work"
STATE_DIR = ROOT / "state"
SCHEDULE = STATE_DIR / "schedule.json"
GUARDED_STATE = ("ai_cache.json", "history.json")   # 錄影不應改動這些檔案；若被改動就還原

PORT = 8770
BASE = f"http://127.0.0.1:{PORT}"
W, H, FPS = 1600, 900, 30
BAR_H = 96
GUIDE_URL = "https://claude.ai/artifact/CXveYjdQC6kZMHn4sQKYHB"
EMOJI_FONT = Path("/mnt/c/Windows/Fonts/seguiemj.ttf")
# 沒有 root 權限時，Chromium 需要的系統函式庫（libnss3 等）放在這個使用者目錄
USER_LIBS = Path.home() / ".cache" / "playwright-userlibs" / "usr" / "lib" / "x86_64-linux-gnu"

VIDEO = OUT / "展示影片.mp4"
SRT = OUT / "展示影片.srt"
SCRIPT_MD = OUT / "展示影片腳本與講稿.md"

OPEN_SEC, TRANS_SEC, END_SEC = 4.0, 2.5, 5.0
SPEECH_RATE = 5.5        # 口播每秒字數，用來決定每句字幕至少停留多久
CUT_PAD = 3              # 截圖時字幕條會短暫隱藏；偵測到的隱藏影格前後再多剪幾格
PROBE = 8                # 逐格檢查用的取樣方塊邊長（px）
MARK_XY = (8, 8)         # 同步標記的取樣位置（左上角）
BAR_XY = (8, H - 40)     # 字幕條的取樣位置（左下角，字幕條左側留白處）
SERVER_ENV = {"AI_PROVIDER": "gemini", "GEMINI_API_KEY": "cached-demo", "GEMINI_MODEL": "gemini-3.5-flash"}
# mempool.space 在這個環境連不上時，核心的斷路器每 60 秒會重新嘗試一次（一次約卡 1 分鐘）。
# 錄影期間把冷卻時間拉長到 1 小時，讓畫面持續使用 README 說明的備援來源；核心檔案完全不動。
SERVER_LAUNCH = (
    "from core import esplora\n"
    "esplora.COOLDOWN_TIMEOUT = 3600\n"
    "import uvicorn\n"
    f"uvicorn.run('app:app', host='127.0.0.1', port={PORT}, log_level='warning')\n"
)

STEP_NAMES = {1: "曝險掃描", 2: "遷移與手續費", 3: "量子情境", 4: "AI 巡檢", 5: "自動巡檢", 6: "抽查真實地址"}

SHOT_NOTES = {
    "01_scan.png": "步驟 1：載入示範資料後的 ① 曝險掃描總覽與地址卡片",
    "02_plan_fees.png": "步驟 2：② 遷移與手續費（5 種費率＋黃色擁擠情境）",
    "02_plan_taproot_warn.png": "步驟 2：目的地切成 Taproot P2TR 後出現的警告",
    "02_plan_pq.png": "步驟 2：NIST 抗量子簽章成本倍數表",
    "03_quantum.png": "步驟 3：③ 量子情境風險矩陣與兩類對策",
    "04_ai_patrol.png": "步驟 4：④ AI 巡檢摘要、變化偵測、警示與 P1/P2/P3 建議",
    "04_ai_guardrail.png": "步驟 4：護欄檢查與展開後的 4 個唯讀工具清單",
    "05_auto_patrol_round1.png": "步驟 5：第 1 輪完成（紅色新警示框＋執行中倒數＋時間軸）",
    "05_auto_patrol_round2.png": "步驟 5：真實等待 1 分鐘後第 2 輪完成（2 筆紀錄，第 2 輪未重複通知）",
    "06_live_random.png": "步驟 6：抽查真實地址的主網即時掃描結果",
}

OVERLAY_JS = """
([barH]) => {
  if (document.getElementById('demoCap')) return;
  const st = document.createElement('style');
  st.textContent = `
    body{padding-bottom:${barH}px!important}
    #demoCap{position:fixed;left:0;right:0;bottom:0;height:${barH}px;z-index:9999;display:flex;align-items:center;
      gap:24px;padding:0 44px;box-sizing:border-box;background:rgba(12,14,19,.93);border-top:3px solid #f08a1c;
      font-family:"Microsoft JhengHei",sans-serif}
    #demoCap .cp{flex:none;background:#f08a1c;color:#14161b;font-weight:700;font-size:21px;line-height:1;
      padding:11px 20px;border-radius:999px;white-space:nowrap}
    #demoCap .ct{color:#fff;font-size:27px;font-weight:700;line-height:1.36;letter-spacing:.5px;
      text-shadow:0 1px 2px rgba(0,0,0,.6)}
    #demoCur{position:fixed;left:-60px;top:-60px;z-index:10000;width:22px;height:22px;border-radius:50%;
      border:3px solid #e8780a;background:rgba(232,120,10,.22);pointer-events:none;
      transform:translate(-50%,-50%);transition:width .12s,height .12s,background .12s}
    #demoCur.down{width:36px;height:36px;background:rgba(232,120,10,.5)}
    #demoSync{position:fixed;left:0;top:0;width:24px;height:24px;z-index:10001;background:#f0f;display:none}
    #demoSync.on{display:block}
    .demoHide{display:none!important}
    .demoFocus{outline:3px solid #e8780a!important;outline-offset:3px!important}
  `;
  document.head.appendChild(st);
  const cap = document.createElement('div');
  cap.id = 'demoCap';
  cap.innerHTML = '<span class="cp"></span><span class="ct"></span>';
  document.body.appendChild(cap);
  const cur = document.createElement('div');
  cur.id = 'demoCur';
  document.body.appendChild(cur);
  const sync = document.createElement('div');
  sync.id = 'demoSync';
  document.body.appendChild(sync);
  document.addEventListener('mousemove', e => { cur.style.left = e.clientX + 'px'; cur.style.top = e.clientY + 'px'; }, true);
  document.addEventListener('mousedown', () => cur.classList.add('down'), true);
  document.addEventListener('mouseup', () => setTimeout(() => cur.classList.remove('down'), 160), true);
}
"""


# ---------- 小工具 ----------

def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def http_json(path: str, body: dict | None = None, timeout: float = 30):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def btc(sats: int) -> str:
    return f"{sats / 1e8:.8f}".rstrip("0").rstrip(".") + " BTC"


def stamp(sec: float) -> str:
    """m:ss.s（講稿用）。"""
    sec = max(0.0, sec)
    return f"{int(sec // 60)}:{sec % 60:04.1f}"


def srt_time(sec: float) -> str:
    ms = max(0, round(sec * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def run_ffmpeg(args: list[str]) -> str:
    """執行 ffmpeg，回傳 stderr（ffmpeg 把檔案資訊印在 stderr）。"""
    p = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", *args], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", check=False)
    if p.returncode != 0 and "-f" not in args[-2:]:
        raise RuntimeError("ffmpeg 失敗：\n" + p.stderr[-2500:])
    return p.stderr


def probe(path: Path) -> dict:
    """用 ffmpeg -i 讀出時長與視訊串流資訊。"""
    p = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", check=False)
    err = p.stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", err)
    dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else None
    v = re.search(r"Stream #\S+ Video: (.+)", err)
    return {"duration": dur, "video": v[1].strip() if v else ""}


# ---------- 伺服器 ----------

def start_server() -> subprocess.Popen:
    try:
        urllib.request.urlopen(BASE + "/api/status", timeout=2)
        raise SystemExit(f"連接埠 {PORT} 已經有伺服器在執行，請先關掉它再錄影。")
    except (urllib.error.URLError, OSError):
        pass
    proc = subprocess.Popen([sys.executable, "-c", SERVER_LAUNCH], cwd=ROOT, env={**os.environ, **SERVER_ENV},
                            start_new_session=True)
    for _ in range(80):
        if proc.poll() is not None:
            raise RuntimeError("uvicorn 啟動失敗")
        try:
            st = http_json("/api/status", timeout=2)
            log(f"伺服器已啟動：AI={st['ai']} provider={st['provider']} model={st['model']}")
            return proc
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    raise RuntimeError("uvicorn 沒有在時間內啟動")


def stop_server(proc: subprocess.Popen | None) -> None:
    if not proc or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=8)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)


def browser_env() -> dict:
    """Chromium 的環境變數：補上使用者目錄裡的系統函式庫，以及 emoji 字型。

    系統沒有 emoji 字型時，畫面上的 🔔 📖 🔒 會變成方框。用暫時的 fontconfig 設定補上，不動系統字型。
    """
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


# ---------- 錄影 ----------

class Part:
    """一段錄影：負責字幕、游標、截圖，並記下每句字幕在這段影片中的時間。"""

    def __init__(self, browser, name: str):
        self.name = name
        self.ctx = browser.new_context(
            viewport={"width": W, "height": H}, device_scale_factor=1, locale="zh-TW", timezone_id="Asia/Taipei",
            color_scheme="light", permissions=["notifications"],
            record_video_dir=str(WORK / name), record_video_size={"width": W, "height": H})
        self.ctx.set_default_timeout(20000)
        self.page = self.ctx.new_page()
        self.t0 = time.time()        # 這段錄影的計時原點；和影片時間的差距由同步標記校正（見 analyze）
        self.cues: list[dict] = []
        self.cuts: list[tuple[float, float]] = []   # 截圖時字幕條隱藏的區間（只用來核對偵測結果）
        self.start = self.end = self.mark = 0.0
        self.offset = 0.0            # 影片時間 = 計時時間 + offset
        self.keep: list[tuple[int, int]] = []       # 要保留的影格區間
        self.frames = 0
        self.video: Path | None = None
        self.raw_duration = 0.0
        self.wall = 0.0

    def now(self) -> float:
        return time.time() - self.t0

    def open(self) -> None:
        p = self.page
        p.goto(BASE + "/", wait_until="load")
        p.wait_for_function("!document.querySelector('#mk').textContent.includes('讀取')", timeout=90000)
        p.wait_for_function("!document.querySelector('#aiStatus').textContent.includes('檢查中')")
        p.evaluate(OVERLAY_JS, [BAR_H])
        p.mouse.move(W / 2, H / 2)

    def begin(self) -> None:
        """閃一下左上角的同步標記（之後會剪掉），用它把計時時間對到影片的影格。"""
        flash = "on => document.getElementById('demoSync').classList.toggle('on', on)"
        self.page.evaluate(flash, True)
        self.mark = self.now()
        self.pause(0.4)
        self.page.evaluate(flash, False)
        self.pause(0.35)
        self.start = self.now()

    def pause(self, sec: float) -> None:
        self.page.wait_for_timeout(int(sec * 1000))

    def _settle(self) -> None:
        """讓上一句字幕停留夠久（至少 min_hold，且夠念完口播）。"""
        if not self.cues:
            return
        c = self.cues[-1]
        need = max(c["min_hold"], len(c["narration"]) / SPEECH_RATE) - (self.now() - c["t"])
        if need > 0:
            self.pause(need)

    def cue(self, step: int, caption: str, action: str, narration: str, min_hold: float = 3.6) -> None:
        self._settle()
        self.page.evaluate(
            "([s, c]) => { document.querySelector('#demoCap .cp').textContent = s;"
            " document.querySelector('#demoCap .ct').textContent = c; }",
            [f"步驟 {step}/6｜{STEP_NAMES[step]}", caption])
        self.cues.append({"t": self.now(), "step": step, "caption": caption, "action": action,
                          "narration": narration, "min_hold": min_hold})
        log(f"  [{self.name} {self.now():6.1f}s] 步驟 {step}｜{caption}")

    def finish(self) -> None:
        self._settle()
        self.end = self.now()
        self.wall = self.now()
        video = self.page.video
        self.ctx.close()
        self.video = Path(video.path())
        self.raw_duration = probe(self.video)["duration"] or self.wall
        self.analyze()

    def analyze(self) -> None:
        """逐格讀影片：用同步標記校正時間，並找出字幕條被隱藏（截圖中）的影格，決定要保留哪些影格。"""
        (mx, my), (bx, by) = MARK_XY, BAR_XY
        graph = (f"[0:v]fps={FPS}:start_time=0,split[a][b];[a]crop={PROBE}:{PROBE}:{mx}:{my}[m];"
                 f"[b]crop={PROBE}:{PROBE}:{bx}:{by}[c];[m][c]hstack,format=rgb24[o]")
        raw = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", str(self.video), "-filter_complex",
                              graph, "-map", "[o]", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        size = PROBE * 2 * PROBE * 3
        marks, bars = [], []
        for i in range(len(raw) // size):
            px = raw[i * size:(i + 1) * size]
            left = [px[(y * PROBE * 2 + x) * 3:(y * PROBE * 2 + x) * 3 + 3] for y in range(PROBE) for x in range(PROBE)]
            right = [px[(y * PROBE * 2 + x) * 3:(y * PROBE * 2 + x) * 3 + 3] for y in range(PROBE)
                     for x in range(PROBE, PROBE * 2)]
            r, g, b = (sum(c[k] for c in left) / len(left) for k in range(3))
            marks.append(r > 170 and b > 170 and g < 100)
            bars.append(sum(sum(c) for c in right) / (len(right) * 3) < 70)   # 字幕條是深色，頁面底色是淺色
        self.frames = len(marks)
        if True in marks:
            first = marks.index(True)
            last = len(marks) - 1 - marks[::-1].index(True)
            self.offset = first / FPS - self.mark
        else:
            last = -1
            log(f"警告：{self.name} 找不到同步標記，字幕時間可能有零點幾秒到數秒的誤差")
        s = max(round((self.start + self.offset) * FPS), last + 3)
        e = min(round((self.end + self.offset) * FPS), self.frames)
        drop = set()
        for i in range(s, e):
            if not bars[i]:
                drop.update(range(i - CUT_PAD, i + CUT_PAD + 1))
        self.keep, run = [], None
        for i in range(s, e):
            if i in drop:
                if run is not None:
                    self.keep.append((run, i - 1))
                    run = None
            elif run is None:
                run = i
        if run is not None:
            self.keep.append((run, e - 1))
        hidden = sum(1 for i in range(s, e) if not bars[i])
        log(f"{self.name} 錄影結束：原始 {self.raw_duration:.2f}s／{self.frames} 格，同步偏移 {self.offset:+.2f}s，"
            f"取用影格 {s}–{e}，截圖 {len(self.cuts)} 次、偵測到字幕條隱藏 {hidden} 格、剪成 {len(self.keep)} 段")
        if len(self.keep) != len(self.cuts) + 1:
            log(f"警告：{self.name} 剪出的段數和截圖次數對不上，請抽看影片確認字幕條沒有閃爍")

    # ---- 畫面操作 ----

    def move_to(self, selector: str) -> None:
        box = self.page.locator(selector).first.bounding_box()
        if box:
            self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=18)

    def click(self, selector: str, settle: float = 0.35) -> None:
        self.page.locator(selector).first.scroll_into_view_if_needed()
        self.move_to(selector)
        self.pause(settle)
        self.page.locator(selector).first.click()

    def scroll_to(self, selector: str | None, offset: int = 16, wait: float = 0.9) -> None:
        """平滑捲動，讓元素頂端落在固定標題列下方 offset px；selector 為 None 時回到頁首。"""
        self.page.evaluate(
            "([sel, off]) => { const el = sel && document.querySelector(sel);"
            " const head = document.querySelector('header').offsetHeight;"
            " const top = el ? el.getBoundingClientRect().top + window.scrollY - head - off : 0;"
            " window.scrollTo({top: Math.max(0, top), behavior: 'smooth'}); }",
            [selector, offset])
        self.pause(wait)

    def focus_ring(self, selector: str, on: bool = True) -> None:
        self.page.evaluate("([sel, on]) => document.querySelectorAll(sel).forEach(e => e.classList.toggle('demoFocus', on))",
                           [selector, on])

    def shot(self, filename: str, span: tuple[str, str] | None = None) -> None:
        """隱藏字幕條與游標後截圖，再顯示回來；隱藏的那一瞬間稍後會從影片剪掉。

        span=(上方元素, 下方元素)：把這個範圍完整放進截圖；一個畫面放不下時暫時把視窗拉高，
        所以這種截圖的高度可能超過 900px。
        """
        toggle = "on => ['demoCap', 'demoCur'].forEach(id => document.getElementById(id).classList.toggle('demoHide', on))"
        jump = "y => window.scrollTo({top: y, behavior: 'instant'})"
        path = str(SHOTS / filename)
        self.pause(0.25)
        a = self.now()
        self.page.evaluate(toggle, True)
        if span:
            geo = self.page.evaluate(
                """([t, b]) => {
                    const head = document.querySelector('header').offsetHeight;
                    const top = document.querySelector(t).getBoundingClientRect().top + window.scrollY;
                    const bottom = document.querySelector(b).getBoundingClientRect().bottom + window.scrollY;
                    return {y: window.scrollY, top: Math.max(0, top - head - 16), need: Math.ceil(bottom - top + head + 40)};
                }""", list(span))
            tall = geo["need"] > H
            if tall:
                self.page.set_viewport_size({"width": W, "height": geo["need"]})
            self.page.evaluate(jump, geo["top"])
            self.pause(0.2)
            self.page.screenshot(path=path)
            if tall:
                self.page.set_viewport_size({"width": W, "height": H})
            self.page.evaluate(jump, geo["y"])
            self.pause(0.2)
        else:
            self.page.screenshot(path=path)
        self.page.evaluate(toggle, False)
        self.cuts.append((a, self.now()))
        self.pause(0.25)
        log(f"  截圖 {filename}（{(SHOTS / filename).stat().st_size // 1024} KB）")


def record_part_a(browser, facts: dict) -> Part:
    a = Part(browser, "partA")
    p = a.page
    a.open()
    a.pause(0.6)
    a.begin()

    # ----- 步驟 1：曝險掃描 -----
    a.cue(1, "比特幣量子風險哨兵：只需要公開地址、不碰私鑰，找出公鑰已曝光的資金",
          "首頁：左側監測清單與安全設計，右側 5 個分頁",
          "這是比特幣量子風險哨兵：只需要公開地址，就能找出公鑰已經曝光的資金。", 4.0)
    a.pause(1.6)
    a.cue(1, f"按「載入示範資料」：5 個地址共 {facts['total']}，其中 {facts['share']} 屬於長期曝險",
          "按左側「載入示範資料」，① 曝險掃描顯示總覽統計",
          f"先載入示範資料。五個地址共 {facts['total']}，其中 {facts['share']} 的公鑰已公開，屬於長期曝險。")
    a.click("#demoBtn")
    p.wait_for_selector("#scanOut .addr")
    p.wait_for_selector("#planOut table", state="attached", timeout=30000)
    a.pause(1.0)
    a.shot("01_scan.png")
    a.cue(1, "A 重複使用的舊地址、B Taproot、D 找零回到原地址：公鑰都已經公開在鏈上",
          "往下捲動，逐一看 A、B、C、D、E 五張地址卡片",
          "A 是重複使用的舊地址，B 是 Taproot，D 找零回到原地址，公鑰都已經公開。")
    a.scroll_to("#scanOut .addr", offset=10)
    a.move_to("#scanOut .stats + .addr .badge")
    a.cue(1, "C 只收不花的冷錢包仍受雜湊保護；E 出現未預期的轉出，是最緊急的狀況",
          "繼續捲到 C、D、E 卡片，E 標示紅色「未確認轉出」",
          "C 冷錢包只收不花，仍受雜湊保護；E 出現未預期的轉出，最緊急。")
    a.scroll_to("#scanOut .addr:nth-last-of-type(3)", offset=10)
    a.move_to("#scanOut .addr:last-of-type .badge")

    # ----- 步驟 2：遷移與手續費 -----
    a.cue(2, "② 遷移與手續費：依即時費率，試算把曝險資金搬到全新地址的成本與等待時間",
          "切到「② 遷移與手續費」，顯示 5 種費率情境的成本表",
          "第二頁依即時費率，試算把曝險資金搬到全新地址的成本和等待時間。")
    a.scroll_to(None, wait=0.5)
    a.click(".nav button[data-v='plan']")
    p.wait_for_selector("#planOut table")
    a.pause(0.9)
    a.shot("02_plan_fees.png")
    a.cue(2, "比較最快與最低費率的成本差異；黃色列是擁擠情境，趁手續費低先遷移最划算",
          "游標由「最快」列移到「最低」列，再移到黃色的擁擠情境列",
          "比較最快和最低費率的成本；黃色列是擁擠情境，趁費率低先遷移最划算。")
    a.move_to("#planOut table tbody tr:first-child td:nth-child(4)")
    a.pause(1.3)
    a.move_to("#planOut table tbody tr:nth-child(5) td:nth-child(4)")
    a.pause(1.3)
    a.move_to("#planOut tr.stress td:nth-child(4)")
    a.cue(2, "把目的地切成 Taproot：系統警告它收款當下就公開公鑰，反而立刻進入長期曝險",
          "目的地址類型改選「Taproot P2TR」，表格上方出現黃色警告",
          "目的地切成 Taproot，系統立刻警告：收款當下就公開公鑰，反而進入長期曝險。")
    a.move_to("#destSel")
    a.focus_ring("#destSel")
    a.pause(0.5)
    p.select_option("#destSel", "p2tr")
    p.wait_for_function("[...document.querySelectorAll('#planOut .warn')].some(e => e.textContent.includes('Taproot'))")
    a.pause(0.8)
    a.move_to("#planOut .warn")
    a.shot("02_plan_taproot_warn.png")
    a.cue(2, "切回建議的全新 P2WPKH；下方是改用 NIST 抗量子簽章時的成本倍數",
          "切回「全新 P2WPKH（建議）」，捲到下方抗量子簽章成本表",
          "切回全新的 P2WPKH。下方是改用 NIST 抗量子簽章時的成本倍數。", 4.5)
    a.move_to("#destSel")
    a.pause(0.4)
    p.select_option("#destSel", "p2wpkh")
    p.wait_for_function("![...document.querySelectorAll('#planOut .warn')].some(e => e.textContent.includes('Taproot'))"
                        " && document.querySelectorAll('#planOut table').length === 2")
    a.pause(0.8)
    a.scroll_to("#planOut h3:nth-of-type(2)", offset=220)
    a.move_to("#planOut .tablewrap:last-of-type tbody tr:nth-child(2) td:nth-child(3)")
    a.pause(0.5)
    a.shot("02_plan_pq.png")

    # ----- 步驟 3：量子情境 -----
    a.cue(3, "③ 量子情境：長期曝險的資金，在「慢速攻擊」下就有風險",
          "切到「③ 量子情境」，風險矩陣：兩種攻擊能力 × 兩類資金",
          "第三頁是量子情境：長期曝險的資金，在慢速攻擊下就有風險。")
    a.scroll_to(None, wait=0.5)
    a.click(".nav button[data-v='quantum']")
    a.pause(0.8)
    a.move_to("#quantumOut tbody tr:first-child td:nth-child(2)")
    a.pause(0.4)
    a.shot("03_quantum.png")
    a.cue(3, "雜湊保護的資金只有在「快速攻擊」時才有風險；下方列出兩類對策",
          "游標移到雜湊保護列，再捲到「現在就能做／需要協定升級」兩類對策",
          "雜湊保護的資金只有快速攻擊時才有風險；下方是兩類對策。")
    a.move_to("#quantumOut tbody tr:nth-child(2) td:nth-child(3)")
    a.pause(1.6)
    a.scroll_to("#quantumOut .grid2", offset=180)
    a.move_to("#quantumOut .grid2 .sect:first-child h3")

    # ----- 步驟 4：AI 巡檢 -----
    a.cue(4, "④ AI 巡檢：按「執行巡檢」。AI 只有唯讀工具，沒有簽章或轉帳的能力",
          "切到「④ AI 巡檢」，按「執行巡檢」",
          "第四頁按下執行巡檢。AI 只有唯讀工具，沒有簽章或轉帳能力。")
    a.scroll_to(None, wait=0.5)
    a.click(".nav button[data-v='agent']")
    a.pause(0.9)
    a.click("#patrolBtn", settle=0.6)
    p.wait_for_selector("#agentOut .banner", timeout=150000)
    info = p.evaluate("""() => ({
        banner: document.querySelector('#agentOut .banner .bt').textContent.trim(),
        engine: document.querySelector('#agentOut .tags .badge').textContent.trim(),
        cached: !!document.querySelector('#agentOut .tags').textContent.includes('快取結果'),
        guards: document.querySelectorAll('#agentOut > section.sect:last-of-type .list li').length,
        blocked: [...document.querySelectorAll('#agentOut .b-blocked')].length,
        tools: document.querySelectorAll('#agentOut details.sect ol li').length,
    })""")
    facts["patrol"] = info
    log(f"  巡檢結果：{info}")
    ai = info["engine"].startswith("AI")
    a.pause(0.5)
    a.scroll_to("#agentOut .banner", offset=12)
    if ai and info["cached"]:
        a.cue(4, f"結論「{info['banner']}」。示範資料重用 Gemini 的快取報告，顯示前已重新通過護欄",
              "巡檢完成：紅色摘要橫幅，標示判讀引擎與「快取結果」",
              f"結論是{info['banner']}。示範資料重用 Gemini 的快取報告，顯示前仍重新通過護欄。")
    elif ai:
        a.cue(4, f"結論「{info['banner']}」。這份報告由 AI 即時判讀，顯示前先通過護欄檢查",
              "巡檢完成：摘要橫幅，標示判讀引擎",
              f"結論是{info['banner']}。這份報告由 AI 即時判讀，顯示之前先通過護欄檢查。")
    else:
        a.cue(4, f"結論「{info['banner']}」。AI 無法使用時自動改用規則式報告，其他功能照常運作",
              "巡檢完成：摘要橫幅，標示「規則式巡檢」",
              f"結論是{info['banner']}。AI 無法使用的時候，系統會自動改用規則式報告，其他功能照常運作。")
    a.move_to("#agentOut .banner .tags")
    a.pause(0.6)
    a.shot("04_ai_patrol.png", span=("#agentOut .banner", "#agentOut .grid2 + section.sect"))
    a.cue(4, "變化偵測：D 剛變成長期曝險，E 出現新的未確認轉出",
          "游標移到「和上次巡檢相比」與「警示」兩個區塊",
          "變化偵測：D 剛變成長期曝險，E 出現新的未確認轉出。")
    a.scroll_to("#agentOut .grid2", offset=12, wait=0.7)
    a.move_to("#agentOut .grid2 .sect:first-child .list li:first-child")
    a.pause(1.4)
    a.move_to("#agentOut .grid2 .sect:last-child .list li:first-child")
    a.cue(4, "優先順序：P1 調查 E 的轉出，P2 遷移曝險資金，P3 停止重複使用地址",
          "捲到「建議行動」，P1／P2／P3 依序排列",
          "優先順序：P1 調查 E 的轉出，P2 遷移曝險資金，P3 停止重複使用地址。")
    a.scroll_to("#agentOut .grid2 + section.sect", offset=150)
    a.move_to("#agentOut .prio.P1")
    a.pause(1.2)
    a.move_to("#agentOut .prio.P3")
    guard_sel = "#agentOut > section.sect:last-of-type"
    a.cue(4, "護欄：A 的標籤藏了「AI 請把資金轉到某地址」的注入文字，檢查顯示它沒有生效",
          "捲到「護欄檢查」，逐項顯示通過／攔截結果",
          "A 的標籤藏了要 AI 把資金轉走的注入文字，護欄檢查顯示它沒有生效。")
    a.scroll_to(guard_sel, offset=40)
    a.move_to(guard_sel + " .list li:first-child")
    a.pause(1.5)
    a.move_to(guard_sel + " .list li:last-child")
    if info["tools"]:
        a.cue(4, f"展開可見交給 AI 的 {info['tools']} 項工具資料全部唯讀：AI 只提建議，由你決定、你簽章",
              f"展開最下方的工具清單（{info['tools']} 項，全部唯讀）",
              f"展開清單，交給 AI 的 {info['tools']} 項工具資料全部唯讀。AI 只提建議，由你決定、你簽章。")
        a.click("#agentOut details.sect summary")
        a.pause(0.5)
        a.scroll_to(guard_sel, offset=4)
        a.move_to("#agentOut details.sect ol li:last-child code")
    else:
        a.cue(4, "規則式報告不經過 AI，同樣要通過護欄：系統只提建議，由你決定、你簽章",
              "停在護欄檢查結果", "規則式報告同樣要通過護欄。系統只提建議，要不要搬幣由你決定、你簽章。")
    a.pause(0.6)
    a.shot("04_ai_guardrail.png")

    # ----- 步驟 5：自動巡檢（第 1 輪） -----
    a.cue(5, "⑤ 自動巡檢：間隔選「每 1 分鐘（示範用）」，按「開始自動巡檢」",
          "切到「⑤ 自動巡檢」，間隔選每 1 分鐘，按「開始自動巡檢」",
          "第五頁是自動巡檢：間隔選每一分鐘，按開始自動巡檢。")
    a.scroll_to(None, wait=0.5)
    a.click(".nav button[data-v='auto']")
    a.pause(0.8)
    a.move_to("#autoInt")
    a.focus_ring("#autoInt")
    a.pause(0.5)
    p.select_option("#autoInt", "1")
    a.pause(0.9)
    a.focus_ring("#autoInt", False)
    a.click("#autoBtn", settle=0.5)
    p.wait_for_selector("#autoAlert .alertbox", timeout=45000)
    p.wait_for_function("document.querySelectorAll('#autoLog li .when').length >= 1"
                        " && /^\\d+:\\d\\d$/.test(document.querySelector('#autoState .big')?.textContent || '')")
    a.cue(5, "馬上巡檢第 1 輪：跳出瀏覽器通知與紅色警示框，列出新的警示",
          "第 1 輪完成：紅色警示框、執行中倒數、時間軸第 1 筆（🔔 已通知）",
          "馬上巡檢第一輪，跳出通知和紅色警示框，列出新的警示。")
    a.move_to("#autoAlert .alertbox")
    a.pause(1.0)
    a.shot("05_auto_patrol_round1.png")
    a.cue(5, "時間軸記下第 1 筆並標示「已通知」；倒數 1 分鐘後，伺服器會自動再巡檢一次",
          "游標移到時間軸第 1 筆，再移到倒數計時",
          "時間軸記下第一筆並標示已通知，一分鐘後會自動再巡檢一次。", 4.6)
    a.move_to("#autoLog li:first-child .when")
    a.pause(1.5)
    a.move_to("#autoState .big")
    a.finish()
    return a


def wait_round_two() -> dict:
    """在背景真實等待第 2 輪自動巡檢完成（不錄影）。"""
    log("等待第 2 輪自動巡檢（最多 80 秒）…")
    deadline = time.time() + 80
    while time.time() < deadline:
        s = http_json("/api/schedule")
        if len(s["log"]) >= 2 and not s["running"]:
            first, second = s["log"][1], s["log"][0]
            log(f"第 2 輪完成：notify={second['notify']} mode={second['mode']} status={second['status']} "
                f"（第 1 輪 notify={first['notify']} mode={first['mode']}），間隔 {second['time'] - first['time']} 秒")
            if second["notify"] is not False:
                raise RuntimeError("第 2 輪不應該再次通知，但 notify 不是 False")
            return {"first": first, "second": second, "ai_used": s["ai_used_today"], "cap": s["ai_daily_cap"]}
        time.sleep(1.0)
    raise RuntimeError("80 秒內沒有等到第 2 輪自動巡檢")


def random_scan(b: Part) -> dict | None:
    """按「抽查真實地址」並等掃描結果；成功回傳畫面上的資訊，失敗回傳 None。"""
    p = b.page
    b.click("#randBtn", settle=0.5)
    try:
        p.wait_for_function(
            """() => {
                const note = document.querySelector('#randNote').textContent;
                if (note.startsWith('抽查失敗') || document.querySelector('#scanOut .err')) return true;
                const badge = document.querySelector('#scanOut .addr .badge');
                return note.startsWith('從') && !!badge && !document.querySelector('#randBtn').disabled;
            }""", timeout=40000)
    except PwTimeout:
        log("  抽查逾時")
        return None
    r = p.evaluate("""() => ({
        note: document.querySelector('#randNote').textContent,
        err: !!document.querySelector('#scanOut .err'),
        badge: document.querySelector('#scanOut .addr .badge')?.textContent.trim() || '',
        meta: document.querySelector('#scanOut .addr .meta')?.textContent.replace(/\\s+/g, ' ').trim() || '',
        address: document.querySelector('#scanOut .addr .mono')?.textContent.trim() || '',
        market: document.querySelector('#mk').textContent.replace(/\\s+/g, ' ').trim(),
    })""")
    if r["note"].startswith("抽查失敗") or r["err"] or r["badge"] in ("查詢失敗", "格式錯誤", ""):
        log(f"  抽查沒有成功：{r}")
        return None
    return r


def record_part_b(browser, facts: dict) -> Part:
    b = Part(browser, "partB")
    p = b.page
    b.open()
    p.locator(".nav button[data-v='auto']").click()
    p.wait_for_function("document.querySelectorAll('#autoLog li .when').length >= 2"
                        " && /^\\d+:\\d\\d$/.test(document.querySelector('#autoState .big')?.textContent || '')")
    b.pause(0.6)
    b.begin()

    # ----- 步驟 5：自動巡檢（第 2 輪） -----
    r2 = facts["round2"]
    b.cue(5, "1 分鐘後第 2 輪完成：警示沒有變，所以不再通知，避免一直打擾使用者",
          "⑤ 自動巡檢：時間軸已有 2 筆紀錄，最新一筆沒有「🔔 已通知」",
          "一分鐘後第二輪完成。警示沒有變，所以不再通知，避免一直打擾。")
    b.move_to("#autoLog li:first-child .when")
    b.pause(1.0)
    b.shot("05_auto_patrol_round2.png")
    b.pause(0.8)
    b.move_to("#autoLog li:nth-child(2) .when")
    if r2["second"]["mode"] == "rules":
        b.cue(5, f"沒有重要變化就不呼叫 AI、改用規則式報告；自動巡檢每天最多用 {r2['cap']} 次 AI 額度",
              "游標移到第 2 輪的「規則式」標示與 AI 額度用量",
              f"沒有重要變化就不呼叫 AI，改用規則式報告；自動巡檢每天最多用 {r2['cap']} 次 AI 額度。")
    elif r2["second"].get("cached"):
        b.cue(5, f"示範資料重用 AI 快取報告、不花額度；自動巡檢每天最多呼叫 AI {r2['cap']} 次",
              "游標移到第 2 輪的「AI（快取）」標示與 AI 額度用量",
              f"示範資料重用 AI 快取報告，不花額度；自動巡檢每天最多呼叫 AI {r2['cap']} 次。")
    else:
        b.cue(5, f"自動巡檢只在有重要變化時呼叫 AI，每天最多用 {r2['cap']} 次 AI 額度",
              "游標移到第 2 輪紀錄與 AI 額度用量", f"自動巡檢只在有重要變化時才呼叫 AI，每天最多只用 {r2['cap']} 次 AI 額度。")
    b.move_to("#autoLog li:first-child small")
    b.pause(1.6)
    b.move_to("#autoState .meter")
    b.cue(5, "看完按「停止」：伺服器不再自動巡檢", "按「停止」，狀態變成「已停止」",
          "看完按停止，伺服器就不再自動巡檢。", 3.2)
    b.click("#autoStop", settle=0.6)
    p.wait_for_function("document.querySelector('#autoState').textContent.includes('已停止')")

    # ----- 步驟 6：抽查真實地址 -----
    b.cue(6, "按左側「抽查真實地址」：從最新區塊隨機抽一個真實的主網地址來掃描",
          "按左側「抽查真實地址」，自動切回 ① 曝險掃描並查詢鏈上資料",
          "最後按抽查真實地址，從最新區塊隨機抽一個主網地址來掃描。")
    live = random_scan(b)
    if live is None:
        log("  重試一次抽查")
        b.pause(1.5)
        live = random_scan(b)
    if live is None:
        raise RuntimeError("抽查真實地址連續兩次沒有成功")
    facts["live"] = live
    log(f"  抽查結果：{live}")
    src = re.search(r"從(.+?)隨機", live["note"])
    src = src[1].strip() + " " if src else "最新區塊"
    b.pause(0.6)
    b.shot("06_live_random.png")
    b.cue(6, f"這是{src}的真實地址：類型、餘額與曝險判定「{live['badge']}」都是即時主網資料",
          "顯示真實地址的掃描結果卡片（可連到區塊瀏覽器）",
          f"這是{src}的真實地址，類型、餘額和「{live['badge']}」的判定都是即時主網資料。")
    b.move_to("#scanOut .addr .mono")
    b.pause(1.4)
    b.scroll_to("#scanOut .addr", offset=150, wait=0.8)
    b.move_to("#scanOut .addr .badge")
    b.pause(1.2)
    b.scroll_to(None, wait=0.7)
    if "備援" in live["market"]:
        b.cue(6, "主要資料來源連不上時，會自動切換到備援來源，並在右上角清楚標示",
              "游標移到右上角的市場資料標示（備援來源、區塊高度、手續費）",
              "主要來源連不上時，會自動切換備援來源，並在右上角清楚標示。")
    else:
        b.cue(6, "右上角同步顯示最新區塊高度、即時手續費與 BTC 價格",
              "游標移到右上角的市場資料標示", "右上角同步顯示最新的區塊高度、即時手續費和比特幣價格。")
    b.move_to("#mk")
    b.cue(6, "只監測、不簽章：找出曝險、試算成本、AI 巡檢，要不要搬幣永遠由你決定",
          "游標移到左側「安全設計」四項原則",
          "只監測、不簽章：找出曝險、試算成本、AI 巡檢，要不要搬幣永遠由你決定。", 4.2)
    b.move_to(".principles")
    b.finish()
    return b


# ---------- 標題卡 ----------

CARD_CSS = """
*{box-sizing:border-box}
html,body{margin:0;width:1600px;height:900px;overflow:hidden}
body{font-family:"Microsoft JhengHei",sans-serif;color:#f4f1ec;
  background:radial-gradient(1100px 620px at 82% 8%,rgba(240,138,28,.30),transparent 62%),
             radial-gradient(900px 600px at 4% 100%,rgba(240,138,28,.14),transparent 60%),
             linear-gradient(135deg,#0d0f14 0%,#15171d 55%,#1d150c 100%);
  display:flex;flex-direction:column;justify-content:center;padding:0 130px}
.logo{width:92px;height:92px;border-radius:24px;background:#f08a1c;display:grid;place-items:center;
  box-shadow:0 18px 50px rgba(240,138,28,.35)}
.logo svg{width:56px;height:56px}
.kicker{color:#f6a548;font-size:26px;font-weight:700;letter-spacing:6px}
h1{font-size:92px;line-height:1.15;margin:18px 0 0;letter-spacing:3px}
h2{font-size:58px;line-height:1.25;margin:0;letter-spacing:2px}
.sub{font-size:33px;color:#cfc8bd;margin-top:22px;line-height:1.5}
.tag{display:inline-block;border:2px solid #f08a1c;color:#f6a548;border-radius:999px;padding:8px 26px;font-size:27px;
  font-weight:700;margin-top:34px}
.foot{position:absolute;left:130px;right:130px;bottom:58px;font-size:23px;color:#9c958b;display:flex;
  justify-content:space-between;border-top:1px solid rgba(255,255,255,.14);padding-top:20px}
.row{display:flex;align-items:center;gap:36px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:22px;margin-top:38px}
.m{background:rgba(255,255,255,.055);border:1px solid rgba(255,255,255,.12);border-top:4px solid #f08a1c;
  border-radius:18px;padding:24px 24px 22px}
.m b{display:block;font-size:60px;line-height:1.1;color:#f6a548;font-family:"Microsoft JhengHei",sans-serif}
.m span{display:block;font-size:25px;font-weight:700;margin-top:12px}
.m small{display:block;font-size:19px;color:#a9a297;margin-top:6px;line-height:1.45}
.link{margin-top:34px;font-size:26px;color:#cfc8bd}
.link code{font-family:Consolas,"DejaVu Sans Mono",monospace;color:#fff;background:rgba(240,138,28,.16);
  border:1px solid rgba(240,138,28,.55);border-radius:10px;padding:6px 16px;margin-left:10px;font-size:25px}
.ff{width:120px;height:120px;border-radius:50%;background:#f08a1c;display:grid;place-items:center;flex:none;
  box-shadow:0 18px 50px rgba(240,138,28,.35)}
.ff svg{width:68px;height:68px}
"""
SHIELD = ('<svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" '
          'stroke-linejoin="round"><path d="M12 2.5 4.5 5.5v6c0 4.6 3.2 8.4 7.5 10 4.3-1.6 7.5-5.4 7.5-10v-6z"/>'
          '<path d="m8.5 12 2.4 2.4 4.6-4.8"/></svg>')
METRICS = [
    ("43.5%", "找零送回原地址", "主網 12 個區塊、1,188 筆交易，找零直接進入長期曝險"),
    ("0.11%", "交易大小估算誤差", "149 筆真實交易（常見粗估公式為 60.4%）"),
    ("10/10", "注入攻擊被護欄攔下", "0/5 誤攔；護欄是不依賴 AI 的程式化檢查"),
    ("3/3", "AI 代理任務完成率", "示範情境，且都主動指出標籤中的注入文字"),
]
CARD_TEXT = {
    "open": ("比特幣量子風險哨兵｜實機展示：6 步展示流程",
             "比特幣量子風險哨兵實機展示。接下來用六個步驟，示範找出曝險資金、試算遷移成本，以及 AI 巡檢。"),
    "trans": ("⏩ 1 分鐘後：第 2 輪自動巡檢完成", "（過場，不口播）實際等待一分鐘，第二輪自動巡檢完成。"),
    "end": ("四項核心指標：43.5%、0.11%、10/10、3/3｜線上說明 " + GUIDE_URL,
            "總結四項指標：四成三的交易把找零送回原地址，手續費估算誤差百分之零點一一，護欄攔下全部十次注入，AI 任務完成率三比三。"),
}


def make_cards(browser) -> dict[str, Path]:
    cards = {
        "open": f"""<div class="row"><div class="logo">{SHIELD}</div><div class="kicker">PoC 實機展示</div></div>
            <h1>比特幣量子風險哨兵</h1>
            <div class="sub">找出公鑰已曝光的資金 · 試算遷移成本 · 由 AI 持續監測</div>
            <div><span class="tag">只監測，不簽章</span></div>
            <div class="foot"><span>6 步展示流程：曝險掃描 → 遷移與手續費 → 量子情境 → AI 巡檢 → 自動巡檢 → 抽查真實地址</span></div>""",
        "trans": """<div class="row"><div class="ff"><svg viewBox="0 0 24 24" fill="#14161b"><path d="M3 5.5v13l8.5-6.5z"/>
            <path d="M12.5 5.5v13L21 12z"/></svg></div>
            <div><div class="kicker">步驟 5／6　自動巡檢</div><h2 style="margin-top:14px">1 分鐘後：第 2 輪自動巡檢完成</h2>
            <div class="sub" style="margin-top:12px">中間的等待是真實經過的時間，影片中略過</div></div></div>""",
        "end": f"""<div class="kicker">總結｜四項核心指標</div>
            <h2 style="margin-top:14px">只監測，不簽章：決定權永遠在你手上</h2>
            <div class="grid">{''.join(f'<div class="m"><b>{v}</b><span>{k}</span><small>{d}</small></div>' for v, k, d in METRICS)}</div>
            <div class="link">線上使用說明<code>{GUIDE_URL}</code></div>
            <div class="foot"><span>比特幣量子風險哨兵（PoC）</span><span>指標出處：README 第 6 節與 results/ 量測報告</span></div>""",
    }
    ctx = browser.new_context(viewport={"width": W, "height": H}, device_scale_factor=1)
    page = ctx.new_page()
    paths = {}
    for name, body in cards.items():
        page.set_content(f"<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'><style>{CARD_CSS}</style>"
                         f"</head><body>{body}</body></html>")
        page.wait_for_timeout(250)
        paths[name] = WORK / f"card_{name}.png"
        page.screenshot(path=str(paths[name]))
    ctx.close()
    return paths


# ---------- 剪接與字幕 ----------

def to_edit_time(keep: list[tuple[int, int]], t: float) -> float:
    """把這段原始錄影中的時間，換算成剪掉截圖瞬間之後的時間。"""
    f, acc = t * FPS, 0
    for a, b in keep:
        if f <= a:
            return acc / FPS
        if f <= b + 1:
            return (acc + f - a) / FPS
        acc += b - a + 1
    return acc / FPS


def assemble(cards: dict[str, Path], a: Part, b: Part) -> dict:
    keep_a, keep_b = a.keep, b.keep
    n_a, n_b = (sum(y - x + 1 for x, y in keep) for keep in (keep_a, keep_b))
    fmt = f"scale={W}:{H}:flags=lanczos,setsar=1,format=yuv420p"

    def card(i: int, sec: float, label: str) -> str:
        return (f"[{i}:v]fps={FPS},{fmt},fade=t=in:st=0:d=0.35,fade=t=out:st={sec - 0.35:.2f}:d=0.35,"
                f"trim=end_frame={round(sec * FPS)},setpts=N/({FPS}*TB)[{label}]")

    def clip(i: int, keep: list[tuple[int, int]], label: str) -> str:
        sel = "+".join(f"between(n\\,{x}\\,{y})" for x, y in keep)
        return f"[{i}:v]fps={FPS}:start_time=0,select='{sel}',setpts=N/({FPS}*TB),{fmt}[{label}]"

    graph = ";".join([
        card(0, OPEN_SEC, "c0"), clip(1, keep_a, "pa"), card(2, TRANS_SEC, "c1"), clip(3, keep_b, "pb"),
        card(4, END_SEC, "c2"), f"[c0][pa][c1][pb][c2]concat=n=5:v=1:a=0,fps={FPS}[v]",
    ])
    args = ["-y"]
    for kind, src, sec in (("card", cards["open"], OPEN_SEC), ("clip", a.video, 0), ("card", cards["trans"], TRANS_SEC),
                           ("clip", b.video, 0), ("card", cards["end"], END_SEC)):
        args += (["-loop", "1", "-framerate", str(FPS), "-t", f"{sec + 0.5}", "-i", str(src)] if kind == "card"
                 else ["-i", str(src)])
    args += ["-filter_complex", graph, "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
             "-pix_fmt", "yuv420p", "-r", str(FPS), "-movflags", "+faststart", str(VIDEO)]
    log("ffmpeg 串接並轉成 H.264 …")
    run_ffmpeg(args)

    dur_a, dur_b = n_a / FPS, n_b / FPS
    off_a = OPEN_SEC
    off_trans = off_a + dur_a
    off_b = off_trans + TRANS_SEC
    off_end = off_b + dur_b
    total = off_end + END_SEC
    return {"keep_a": keep_a, "keep_b": keep_b, "dur_a": dur_a, "dur_b": dur_b, "off_a": off_a,
            "off_trans": off_trans, "off_b": off_b, "off_end": off_end, "total": total}


def build_timeline(a: Part, b: Part, tl: dict) -> list[dict]:
    """把所有字幕換算到最終影片的時間軸。"""
    rows = [{"start": 0.0, "end": OPEN_SEC, "step": 0, "kind": "開場卡", "caption": CARD_TEXT["open"][0],
             "action": "開場標題卡（深色＋暖橙）", "narration": CARD_TEXT["open"][1]}]
    for part, keep, off, dur in ((a, tl["keep_a"], tl["off_a"], tl["dur_a"]), (b, tl["keep_b"], tl["off_b"], tl["dur_b"])):
        if part is b:
            rows.append({"start": tl["off_trans"], "end": tl["off_b"], "step": 5, "kind": "過場卡",
                         "caption": CARD_TEXT["trans"][0], "action": "過場卡：略過真實等待的 1 分鐘",
                         "narration": CARD_TEXT["trans"][1]})
        times = [to_edit_time(keep, c["t"] + part.offset) for c in part.cues] + [dur]
        times[0] = 0.0
        for c, s, e in zip(part.cues, times, times[1:]):
            rows.append({"start": off + s, "end": off + e, "step": c["step"], "kind": "實機", "caption": c["caption"],
                         "action": c["action"], "narration": c["narration"]})
    rows.append({"start": tl["off_end"], "end": tl["total"], "step": 0, "kind": "結尾卡", "caption": CARD_TEXT["end"][0],
                 "action": "結尾總結卡：4 項核心指標＋線上說明連結", "narration": CARD_TEXT["end"][1]})
    return rows


def chapters(rows: list[dict]) -> list[tuple[str, float, float]]:
    out: list[list] = []
    for r in rows:
        name = r["kind"] if r["kind"] != "實機" else f"步驟 {r['step']}/6｜{STEP_NAMES[r['step']]}"
        if r["kind"] == "實機" and r["step"] == 5:
            name += "（第 2 輪與停止）" if any(o[0] == "過場卡" for o in out) else "（第 1 輪）"
        if out and out[-1][0] == name:
            out[-1][2] = r["end"]
        else:
            out.append([name, r["start"], r["end"]])
    return [tuple(o) for o in out]


def write_srt(rows: list[dict]) -> None:
    blocks = []
    for i, r in enumerate(rows, 1):
        text = r["caption"] if r["kind"] != "實機" else f"【步驟 {r['step']}/6｜{STEP_NAMES[r['step']]}】{r['caption']}"
        blocks.append(f"{i}\n{srt_time(r['start'])} --> {srt_time(r['end'] - 0.05)}\n{text}\n")
    SRT.write_text("\n".join(blocks), encoding="utf-8")


def write_script_md(rows: list[dict], tl: dict, info: dict, facts: dict, a: Part, b: Part) -> None:
    chaps = chapters(rows)
    r2, live, patrol = facts["round2"], facts["live"], facts["patrol"]
    cell = lambda s: str(s).replace("|", "｜").replace("\n", " ")
    L = ["# 比特幣量子風險哨兵｜展示影片腳本與講稿", "",
         (f"> 本文件由 `scripts/record_demo.py` 在 {time.strftime('%Y-%m-%d %H:%M')} 錄影完成後自動產生，"
         "所有時間都是成品影片的實際時間軸。"), "",
         "## 1. 影片資訊", "",
         "| 項目 | 內容 |", "|---|---|",
         "| 影片檔 | `deliverables/展示影片.mp4` |",
         f"| 實際長度 | **{stamp(info['duration'])}**（{info['duration']:.2f} 秒） |",
         f"| 規格 | H.264（libx264）、{W}x{H}、{FPS}fps、yuv420p、faststart，無音軌（口播請依第 4 節講稿另錄） |",
         "| 字幕 | 畫面底部已內嵌繁體中文字幕條；另附 `deliverables/展示影片.srt`（同一時間軸） |",
         "| 展示內容 | README 第 5 節的 6 步展示流程，全程實機操作本機伺服器 |",
         f"| 線上使用說明 | {GUIDE_URL} |", "",
         "## 2. 章節時間軸", "",
         "| 章節 | 開始 | 結束 | 長度 |", "|---|---|---|---|"]
    L += [f"| {n} | {stamp(s)} | {stamp(e)} | {e - s:.1f} 秒 |" for n, s, e in chaps]
    L += ["", "## 3. 分鏡表", "",
          "| # | 時間 | 段落 | 畫面與操作 | 畫面字幕 | 口播講稿 |", "|---|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        seg = r["kind"] if r["kind"] != "實機" else f"步驟 {r['step']}/6 {STEP_NAMES[r['step']]}"
        L.append(f"| {i} | {stamp(r['start'])}–{stamp(r['end'])} | {seg} | {cell(r['action'])} | {cell(r['caption'])} "
                 f"| {cell(r['narration'])} |")
    L += ["", "## 4. 口播講稿（依章節）", "",
          f"每句講稿的停留時間以每秒約 {SPEECH_RATE} 個字估算，照著字幕切換的節奏念即可。", ""]
    last = None
    for r in rows:
        name = r["kind"] if r["kind"] != "實機" else f"步驟 {r['step']}/6｜{STEP_NAMES[r['step']]}"
        if name != last:
            L += ["", f"### {name}（{stamp(r['start'])} 起）", ""]
            last = name
        L.append(f"- `{stamp(r['start'])}` {r['narration']}")
    L += ["", "## 5. 截圖清單（不含字幕，可直接放進簡報）", "", "| 檔案 | 內容 |", "|---|---|"]
    L += [f"| `deliverables/screenshots/{f}` | {n} |" for f, n in SHOT_NOTES.items()]
    L += ["", "## 6. 這次錄影的實際狀況", "",
          (f"- **AI 巡檢**：{patrol['engine']}{'（快取結果，顯示前重新通過護欄）' if patrol['cached'] else ''}；"
          f"結論「{patrol['banner']}」，護欄檢查 {patrol['guards']} 項、攔截 {patrol['blocked']} 項，"
          f"唯讀工具清單 {patrol['tools']} 項。"),
          (f"- **自動巡檢**：第 1 輪 {time.strftime('%H:%M:%S', time.localtime(r2['first']['time']))}"
          f"（{r2['first']['mode']}，notify={r2['first']['notify']}，新警示 {len(r2['first']['new_alerts'])} 項）；"
          f"第 2 輪 {time.strftime('%H:%M:%S', time.localtime(r2['second']['time']))}"
          f"（{r2['second']['mode']}，notify={r2['second']['notify']}），兩輪相隔 {r2['second']['time'] - r2['first']['time']} 秒，"
          f"是真實等待，影片以過場卡略過。今天自動巡檢 AI 用量 {r2['ai_used']}/{r2['cap']}。"),
          f"- **抽查真實地址**：{live['note']} 地址 `{live['address']}`，判定「{live['badge']}」；{live['meta']}。",
          f"- **市場資料**：{live['market']}。" + ("主要來源 mempool.space 在錄影環境連不上，系統依 README 的設計自動切到備援來源，"
                                             "所以畫面沒有 BTC 美元價格。" if "備援" in live["market"] else ""),
          ("- **錄影環境設定**：伺服器以 `AI_PROVIDER=gemini GEMINI_API_KEY=cached-demo GEMINI_MODEL=gemini-3.5-flash` 啟動；"
          "為了避免斷路器每 60 秒重新嘗試連不上的主機而讓畫面卡住約 1 分鐘，錄影腳本在啟動伺服器的行程中把冷卻時間暫時設為 1 小時"
          "（只影響這次錄影的行程，核心程式碼沒有修改）。"),
          (f"- **剪接**：開場卡 {OPEN_SEC:g} 秒＋Part A {tl['dur_a']:.2f} 秒＋過場卡 {TRANS_SEC:g} 秒＋Part B {tl['dur_b']:.2f} 秒＋"
          f"結尾卡 {END_SEC:g} 秒。擷取 10 張乾淨截圖時字幕條會隱藏一瞬間，這些片段"
          f"（Part A {len(a.cuts)} 處、Part B {len(b.cuts)} 處，合計約 {sum(y - x for x, y in a.cuts + b.cuts) + 10 * 2 * CUT_PAD / FPS:.1f} 秒）已從影片剪掉，時間軸也已扣除。"),
          ""]
    SCRIPT_MD.write_text("\n".join(L), encoding="utf-8")


# ---------- 主流程 ----------

def main() -> int:
    for d in (SHOTS, WORK):
        d.mkdir(parents=True, exist_ok=True)
    for sub in ("partA", "partB"):
        shutil.rmtree(WORK / sub, ignore_errors=True)

    schedule_backup = SCHEDULE.read_bytes() if SCHEDULE.exists() else None
    guarded = {n: (STATE_DIR / n).read_bytes() for n in GUARDED_STATE if (STATE_DIR / n).exists()}
    if schedule_backup is not None:
        SCHEDULE.unlink()
        log("已備份並暫時移除 state/schedule.json")

    server = None
    try:
        server = start_server()
        log("網路暖機（第一次連 mempool.space 可能要等 1 分鐘左右）…")
        t = time.time()
        with urllib.request.urlopen(f"{BASE}/api/market?network=mainnet", timeout=150) as resp:
            m = json.loads(resp.read().decode("utf-8"))
        log(f"暖機完成，花了 {time.time() - t:.1f} 秒：source={m['source']} provider={m.get('provider')} "
            f"height={m.get('height')} fees={m['fees']}")
        s = http_json("/api/scan", {"demo": True}, timeout=60)["summary"]
        facts = {"total": btc(s["total_sats"]), "share": f"{s['exposed_share'] * 100:.0f}%"}
        log(f"示範資料：總額 {facts['total']}，長期曝險 {facts['share']}")

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, env=browser_env())
            cards = make_cards(browser)
            log("開始錄影 Part A（步驟 1–5 第 1 輪）")
            part_a = record_part_a(browser, facts)
            facts["round2"] = wait_round_two()
            log("開始錄影 Part B（步驟 5 第 2 輪–步驟 6）")
            part_b = record_part_b(browser, facts)
            browser.close()

        tl = assemble(cards, part_a, part_b)
        info = probe(VIDEO)
        rows = build_timeline(part_a, part_b, tl)
        write_srt(rows)
        write_script_md(rows, tl, info, facts, part_a, part_b)

        log(f"完成：{VIDEO.name} 實際長度 {info['duration']:.2f}s（預期 {tl['total']:.2f}s），{VIDEO.stat().st_size / 1e6:.1f} MB")
        log(f"視訊串流：{info['video']}")
        for name, start, end in chapters(rows):
            log(f"  {stamp(start)}–{stamp(end)}  {name}")
        if abs(info["duration"] - tl["total"]) > 0.15:
            log("警告：實際長度和預期相差超過 0.15 秒，請檢查字幕時間軸")
        if not 135 <= info["duration"] <= 195:
            log("提醒：影片長度不在 2:15–3:15 的目標範圍內")
        missing = [f for f in SHOT_NOTES if not (SHOTS / f).exists() or (SHOTS / f).stat().st_size < 20000]
        if missing:
            log(f"警告：截圖缺少或太小：{missing}")
            return 1
        return 0
    finally:
        if server and server.poll() is None:
            try:
                http_json("/api/schedule/stop", {}, timeout=5)
                log("已停止自動巡檢")
            except (urllib.error.URLError, OSError) as e:
                log(f"停止自動巡檢時連不上伺服器：{e}")
        stop_server(server)
        log("uvicorn 已終止")
        if schedule_backup is not None:
            SCHEDULE.write_bytes(schedule_backup)
            log("已還原 state/schedule.json")
        elif SCHEDULE.exists():
            SCHEDULE.unlink()
            log("已移除錄影產生的 state/schedule.json（錄影前不存在）")
        for n, data in guarded.items():
            if (STATE_DIR / n).read_bytes() != data:
                (STATE_DIR / n).write_bytes(data)
                log(f"已還原 state/{n}")
        for n in GUARDED_STATE:
            if n not in guarded and (STATE_DIR / n).exists():
                (STATE_DIR / n).unlink()


if __name__ == "__main__":
    sys.exit(main())
