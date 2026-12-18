"""Esplora 相容 API 的客戶端：主網與 signet 以 blockstream.info 為主、mempool.space 為備援；testnet4 只有 mempool.space。

- 不需要 API key。相同網址 30 秒內直接用快取，減輕公開服務的負擔。
- 斷路器：某個主機逾時或回 429 後，冷卻期間直接跳過它，避免整個畫面卡住。
- /v1/ 開頭的端點（建議手續費、價格等）只有 mempool.space 提供。
"""
import json
import threading
import time
import urllib.error
import urllib.request

# 一般的 Esplora 端點（地址、交易、區塊）依序嘗試；兩個來源分攤負擔
PROVIDERS = {
    "mainnet": [("blockstream.info", "https://blockstream.info/api"), ("mempool.space", "https://mempool.space/api")],
    "testnet4": [("mempool.space", "https://mempool.space/testnet4/api")],
    "signet": [("blockstream.info", "https://blockstream.info/signet/api"),
               ("mempool.space", "https://mempool.space/signet/api")],
}
V1_HOST = "mempool.space"  # /v1/ 端點只有 mempool.space 提供
BASES = {k: dict(v)[V1_HOST] for k, v in PROVIDERS.items()}
SLOW = 5.0  # 單次回應超過這個秒數，該主機先降級 60 秒
EXPLORERS = {
    "mainnet": "https://mempool.space",
    "testnet4": "https://mempool.space/testnet4",
    "signet": "https://mempool.space/signet",
}

TTL = 30
TIMEOUT = 8
ATTEMPTS = 2           # 同一個主機遇到 5xx 時的嘗試次數
COOLDOWN_TIMEOUT = 60  # 主機逾時後冷卻秒數
COOLDOWN_429 = 30

_cache: dict[str, tuple[float, object, str]] = {}
_down: dict[str, float] = {}
_lock = threading.Lock()


class ApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _fetch(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "btc-quantum-sentinel-poc/0.1"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        body = resp.read().decode("utf-8")
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return body  # 有些端點（例如區塊雜湊）回傳純文字


def get_with_source(network: str, path: str) -> tuple[object, str]:
    """回傳（資料, 實際提供資料的主機）。"""
    if network not in PROVIDERS:
        raise ApiError(f"不支援的網路：{network}")
    providers = PROVIDERS[network]
    if path.startswith("/v1/"):
        providers = [p for p in providers if p[0] == V1_HOST]

    errors = []
    for host, base in providers:
        url = base + path
        now = time.time()
        with _lock:
            hit = _cache.get(url)
            if hit and now - hit[0] < TTL:
                return hit[1], hit[2]
            if _down.get(host, 0) > now:
                errors.append(f"{host} 冷卻中")
                continue
        for attempt in range(ATTEMPTS):
            try:
                t0 = time.time()
                data = _fetch(url)
                with _lock:
                    _cache[url] = (time.time(), data, host)
                    # /v1/ 雖然沒有替代主機，但 market.py 有備援路徑，所以也降級
                    if time.time() - t0 > SLOW and (len(providers) > 1 or path.startswith("/v1/")):
                        _down[host] = time.time() + COOLDOWN_TIMEOUT
                return data, host
            except urllib.error.HTTPError as e:
                msg = e.read().decode("utf-8", "replace")[:200]
                if e.code == 429:
                    with _lock:
                        _down[host] = time.time() + COOLDOWN_429
                    errors.append(f"{host} 限流（429）")
                    break
                if e.code >= 500:
                    errors.append(f"{host} HTTP {e.code}")
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise ApiError(f"HTTP {e.code}：{msg}", e.code) from None  # 4xx 是請求本身的問題，換主機也沒用
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                with _lock:
                    _down[host] = time.time() + COOLDOWN_TIMEOUT
                errors.append(f"{host} 無法連線（{getattr(e, 'reason', e)}）")
                break
    raise ApiError("區塊鏈資料來源暫時無法使用：" + "；".join(errors))


def get(network: str, path: str):
    return get_with_source(network, path)[0]


def explorer_url(network: str, kind: str, ident: str) -> str:
    return f"{EXPLORERS[network]}/{kind}/{ident}"
