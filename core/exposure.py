"""公鑰曝險掃描。

比特幣多數地址只公開「公鑰的雜湊」，要等到花費時才會在交易裡揭露公鑰。
若未來出現能破解橢圓曲線簽章的量子電腦（CRQC），已經公開的公鑰就可能被反推出私鑰。

判斷規則（只依鏈上可觀察的事實）：
- P2TR（Taproot）：地址本身就是（調整後的）公鑰，只要收過款就算曝光。
- P2PKH／P2WPKH：花費過一次就揭露了公鑰；之後還留在地址裡的錢就是「長期曝險」。
- P2SH／P2WSH：花費時會揭露贖回腳本（多簽時包含所有公鑰），規則同上。
"""
from . import address, esplora

HASH_PROTECTED = {"p2pkh", "p2wpkh", "p2sh", "p2wsh"}

EXPOSURE_INFO = {
    "long": ("high", "長期曝險", "公鑰已公開在鏈上，且地址裡還有餘額"),
    "exposed_empty": ("info", "已曝光、無餘額", "公鑰已公開，但目前沒有餘額；請不要再用這個地址收款"),
    "protected": ("low", "雜湊保護中", "公鑰尚未公開，只有花費時的短暫時間會曝光"),
    "unused": ("none", "未使用", "這個地址還沒有任何交易"),
    "unknown": ("info", "無法判斷", "不支援的地址類型"),
}


def classify(parsed: dict, info: dict, utxo_values: list[int] | None, reveal_tx: dict | None) -> dict:
    """純函式：根據地址統計資料判斷曝險狀態（示範模式也用同一個函式）。"""
    cs, ms = info["chain_stats"], info["mempool_stats"]
    balance = cs["funded_txo_sum"] - cs["spent_txo_sum"]
    utxo_count = cs["funded_txo_count"] - cs["spent_txo_count"]
    ever_funded = cs["funded_txo_count"] + ms["funded_txo_count"] > 0
    t = parsed["type"]
    reasons = []

    if t == "p2tr":
        exposed = ever_funded
        if exposed:
            reasons.append("Taproot 地址的內容就是公鑰本身，收款當下公鑰就已經公開。")
    elif t in HASH_PROTECTED:
        exposed = cs["spent_txo_count"] > 0
        if exposed:
            what = "贖回腳本（多簽時包含所有公鑰）" if t in ("p2sh", "p2wsh") else "公鑰"
            reasons.append(f"這個地址曾經花費過，花費交易已經公開了{what}。")
    else:
        exposed = None

    if exposed is None:
        exposure = "unknown"
    elif not ever_funded:
        exposure = "unused"
    elif exposed:
        exposure = "long" if balance > 0 else "exposed_empty"
    else:
        exposure = "protected"
        reasons.append("目前只有公鑰雜湊在鏈上；只要「每個地址只花費一次」，公鑰就不會長期曝光。")

    if cs["funded_txo_count"] > 1:
        reasons.append(f"這個地址收過 {cs['funded_txo_count']} 筆款項（地址重複使用），會增加曝光與隱私風險。")

    in_flight = ms["spent_txo_count"] > 0
    if in_flight:
        reasons.append("記憶池裡有一筆從這個地址轉出、還沒確認的交易。如果不是你發起的，代表私鑰可能已經外洩。")

    level, status_label, headline = EXPOSURE_INFO[exposure]
    return {
        "status": "ok",
        "address": parsed["address"],
        "network": parsed.get("network_name", parsed["network"]),
        "type": t,
        "type_label": parsed["label"],
        "balance_sats": balance,
        "pending_in_sats": ms["funded_txo_sum"],
        "pending_out_sats": ms["spent_txo_sum"],
        "utxo_count": utxo_count,
        "utxo_values": utxo_values,
        "funded_count": cs["funded_txo_count"],
        "spent_count": cs["spent_txo_count"],
        "tx_count": cs["tx_count"],
        "exposed": exposed,
        "exposure": exposure,
        "exposure_label": status_label,
        "level": level,
        "headline": headline,
        "reasons": reasons,
        "reveal_tx": reveal_tx,
        "in_flight_spend": in_flight,
    }


def _find_reveal_tx(network: str, addr: str, max_pages: int = 3) -> dict | None:
    """找出最近一筆「從這個地址花費」的已確認交易，作為公鑰曝光的證據。"""
    txs = esplora.get(network, f"/address/{addr}/txs")
    for _ in range(max_pages):
        for tx in txs:
            if not tx["status"].get("confirmed"):
                continue
            if any((v.get("prevout") or {}).get("scriptpubkey_address") == addr for v in tx["vin"]):
                return {
                    "txid": tx["txid"],
                    "block_time": tx["status"].get("block_time"),
                    "url": esplora.explorer_url(network, "tx", tx["txid"]),
                }
        confirmed = [t for t in txs if t["status"].get("confirmed")]
        if len(confirmed) < 25:
            break
        txs = esplora.get(network, f"/address/{addr}/txs/chain/{confirmed[-1]['txid']}")
    return None


def scan_address(raw: str, network: str, label: str = "") -> dict:
    base = {"address": raw.strip(), "label": label}
    try:
        parsed = address.parse(raw)
    except address.AddressError as e:
        return {**base, "status": "invalid", "error": str(e)}
    expected = "mainnet" if network == "mainnet" else "testnet"
    if parsed["network"] != expected:
        net = "主網" if parsed["network"] == "mainnet" else "測試網"
        return {**base, "status": "invalid", "error": f"這是{net}地址，和目前選擇的網路不符"}
    addr = parsed["address"]
    try:
        info = esplora.get(network, f"/address/{addr}")
        try:
            utxos = esplora.get(network, f"/address/{addr}/utxo")
            values = sorted((u["value"] for u in utxos if u["status"].get("confirmed")), reverse=True)
        except esplora.ApiError:
            values = None  # UTXO 太多時 API 會拒絕列出，改用統計數字估算
        reveal = None
        if parsed["type"] in HASH_PROTECTED and info["chain_stats"]["spent_txo_count"] > 0:
            reveal = _find_reveal_tx(network, addr)
    except esplora.ApiError as e:
        return {**base, "status": "error", "error": str(e)}

    res = classify({**parsed, "network_name": network}, info, values, reveal)
    res["label"] = label
    res["url"] = esplora.explorer_url(network, "address", addr)
    return res


def summarize(results: list[dict]) -> dict:
    ok = [r for r in results if r.get("status") == "ok"]
    by = {k: {"count": 0, "sats": 0} for k in EXPOSURE_INFO}
    for r in ok:
        by[r["exposure"]]["count"] += 1
        by[r["exposure"]]["sats"] += max(r["balance_sats"], 0)
    total = sum(max(r["balance_sats"], 0) for r in ok)
    return {
        "scanned": len(results),
        "valid": len(ok),
        "invalid": sum(1 for r in results if r.get("status") == "invalid"),
        "errors": sum(1 for r in results if r.get("status") == "error"),
        "total_sats": total,
        "exposed_sats": by["long"]["sats"],
        "exposed_share": by["long"]["sats"] / total if total else 0.0,
        "by_exposure": by,
        "in_flight_alerts": [r["address"] for r in ok if r["in_flight_spend"]],
    }
