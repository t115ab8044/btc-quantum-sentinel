"""即時市場資料：建議手續費、記憶池預測區塊、BTC 價格。

優先用 mempool.space；失敗時改用 blockstream.info 的手續費估計；
都失敗時退回固定的備援數值，並在回傳中標明 source。
"""
import math
import time

from . import esplora

FALLBACK = {
    "fees": {"fastestFee": 5, "halfHourFee": 4, "hourFee": 3, "economyFee": 2, "minimumFee": 1},
    "mempool_blocks": [{"medianFee": 4.0, "feeRange": [3.0, 10.0]}, {"medianFee": 2.5, "feeRange": [2.0, 3.0]},
                       {"medianFee": 1.5, "feeRange": [1.0, 2.0]}],
    "price_usd": None,
}


def _from_estimates(est: dict) -> tuple[dict, list[dict]]:
    """blockstream 的 fee-estimates 是「目標確認區塊數 → sat/vB」，轉成和 mempool.space 相同的格式。"""
    e = {int(k): v for k, v in est.items()}
    pick = lambda n: max(1, math.ceil(e[min(e, key=lambda k: abs(k - n))]))
    fees = {"fastestFee": pick(1), "halfHourFee": pick(3), "hourFee": pick(6), "economyFee": pick(144),
            "minimumFee": 1}
    blocks = [{"medianFee": e[i], "feeRange": [e[i]]} for i in sorted(e) if i <= 8]
    return fees, blocks


def snapshot(network: str) -> dict:
    now = int(time.time())
    height = None
    try:
        height = esplora.get(network, "/blocks/tip/height")
    except esplora.ApiError:
        pass
    try:
        fees = esplora.get(network, "/v1/fees/recommended")
        blocks = esplora.get(network, "/v1/fees/mempool-blocks")
        price = None
        if network == "mainnet":  # 測試網的幣沒有市場價值
            try:
                price = esplora.get("mainnet", "/v1/prices").get("USD")
            except esplora.ApiError:
                pass
        return {
            "source": "live", "provider": "mempool.space", "network": network, "fetched_at": now,
            "height": height, "fees": fees,
            "mempool_blocks": [{"medianFee": b["medianFee"], "feeRange": b.get("feeRange", []),
                                "nTx": b.get("nTx")} for b in blocks],
            "price_usd": price,
        }
    except esplora.ApiError as e:
        first_error = str(e)
    try:
        est, host = esplora.get_with_source(network, "/fee-estimates")
        if not isinstance(est, dict) or not est:
            raise esplora.ApiError("沒有可用的手續費估計")
        fees, blocks = _from_estimates(est)
        return {"source": "live", "provider": host, "network": network, "fetched_at": now,
                "height": height, "fees": fees, "mempool_blocks": blocks, "price_usd": None,
                "note": f"mempool.space 的手續費服務暫時無法使用，改用 {host} 的估計，價格暫缺"}
    except esplora.ApiError:
        pass
    return {"source": "fallback", "provider": None, "network": network, "fetched_at": now, "height": height,
            "error": first_error, **FALLBACK}
