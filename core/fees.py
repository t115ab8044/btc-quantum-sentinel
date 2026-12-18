"""交易大小、手續費與確認時間估算，以及「遷移曝險資金」的成本規劃。

交易大小以 weight units（WU）計算，vsize = ceil(weight / 4)。各類輸入的大小採常見單簽情境：
簽章 72 bytes（DER 71 + sighash 1）、壓縮公鑰 33 bytes。
"""
import math

# 每個輸入的 weight（WU）
INPUT_WU = {
    "p2pkh": 148 * 4,      # 非見證 148 bytes
    "p2sh": 364,           # 假設 P2SH-P2WPKH：非見證 64 bytes ×4 + 見證 108
    "p2wpkh": 272,         # 41 ×4 + 見證 108
    "p2wsh": 418,          # 假設 2-of-3 多簽：41 ×4 + 見證 254
    "p2tr": 230,           # Key path：41 ×4 + 見證 66
}
OUTPUT_WU = {t: b * 4 for t, b in {"p2pkh": 34, "p2sh": 32, "p2wpkh": 31, "p2wsh": 43, "p2tr": 43}.items()}
ASSUMPTIONS = {
    "p2sh": "P2SH 輸入假設為包裝的隔離見證（P2SH-P2WPKH）；若是多簽，實際會更大。",
    "p2wsh": "P2WSH 輸入假設為 2-of-3 多簽。",
}
MAX_STANDARD_VB = 100_000  # 單筆標準交易的大小上限

FEE_TIERS = [
    ("fastestFee", "最快（下一個區塊）"),
    ("halfHourFee", "約 30 分鐘"),
    ("hourFee", "約 1 小時"),
    ("economyFee", "經濟"),
    ("minimumFee", "最低可廣播"),
]
# 壓力情境：手續費市場擁擠時（例如大家同時搶著遷移）
STRESS_RATES = [(50, "擁擠：50 sat/vB"), (200, "極度擁擠：200 sat/vB")]

# 假設情境：比特幣未來若採用抗量子簽章（目前尚未採用任何方案）
PQ_SCHEMES = [
    {"id": "fn-dsa-512", "name": "FN-DSA-512（Falcon，NIST 草案標準）", "pk": 897, "sig": 666},
    {"id": "ml-dsa-44", "name": "ML-DSA-44（NIST FIPS 204）", "pk": 1312, "sig": 2420},
    {"id": "slh-dsa-128s", "name": "SLH-DSA-128s（NIST FIPS 205）", "pk": 32, "sig": 7856},
]


def _varint_len(n: int) -> int:
    return 1 if n < 0xFD else 3 if n <= 0xFFFF else 5


def pq_input_wu(pk: int, sig: int) -> int:
    """假設抗量子輸入沿用 P2WPKH 的結構：簽章與公鑰放在見證區，享有見證折扣。"""
    witness = 1 + _varint_len(sig) + sig + _varint_len(pk) + pk
    return 41 * 4 + witness


def tx_weight(input_types: list[str], output_types: list[str], input_wu_override: int | None = None) -> int:
    n_in, n_out = len(input_types), len(output_types)
    segwit = input_wu_override is not None or any(t != "p2pkh" for t in input_types)
    w = (4 + _varint_len(n_in) + _varint_len(n_out) + 4) * 4  # version、輸入輸出數量、locktime
    if segwit:
        w += 2  # marker + flag
    if input_wu_override is not None:
        w += input_wu_override * n_in
    else:
        w += sum(INPUT_WU[t] for t in input_types)
    w += sum(OUTPUT_WU[t] for t in output_types)
    return w


def vsize(weight: int) -> int:
    return math.ceil(weight / 4)


def eta(rate: float, mempool_blocks: list[dict]) -> dict:
    """依記憶池的預測區塊，推估這個費率大約排在第幾個區塊。"""
    for i, b in enumerate(mempool_blocks):
        lo = b["feeRange"][0] if b.get("feeRange") else b["medianFee"]
        if rate >= lo:
            return {"blocks": i + 1, "text": f"約第 {i + 1} 個區塊（約 {(i + 1) * 10} 分鐘）"}
    n = len(mempool_blocks)
    return {"blocks": None, "text": f"排在預測的 {n} 個區塊之後，可能要數小時以上"}


def _sats_to_usd(sats: float, price: float | None) -> float | None:
    return round(sats / 1e8 * price, 2) if price else None


def plan_migration(entries: list[dict], dest_type: str, fees: dict, mempool_blocks: list[dict],
                   price_usd: float | None) -> dict:
    """entries：要遷移的地址，每筆含 address、type、utxo_count、utxo_values（可為 None）、balance_sats。"""
    warnings = []
    if dest_type == "p2tr":
        warnings.append("Taproot（P2TR）地址收款當下就公開公鑰，用來躲避量子風險反而會讓資金立刻進入長期曝險。建議改用全新、從未使用過的 P2WPKH 地址。")
    if dest_type not in OUTPUT_WU:
        raise ValueError(f"不支援的目的地類型：{dest_type}")

    # 展開每個 UTXO；API 沒列出明細時，用餘額平均分配估算
    utxos = []
    for e in entries:
        if e["type"] not in INPUT_WU or e["balance_sats"] <= 0 or e["utxo_count"] <= 0:
            continue
        vals = e.get("utxo_values")
        if not vals:
            vals = [e["balance_sats"] // e["utxo_count"]] * e["utxo_count"]
            warnings.append(f"{e['address'][:12]}… 的 UTXO 太多，API 未列出明細，以平均值估算。")
        utxos += [{"address": e["address"], "type": e["type"], "value": v} for v in vals]
    if not utxos:
        return {"ok": False, "error": "沒有需要遷移的曝險資金。", "warnings": warnings}

    rates = [(k, label, fees[k]) for k, label in FEE_TIERS] + [(f"stress{r}", label, r) for r, label in STRESS_RATES]
    rows = []
    for key, label, rate in rates:
        # 花費成本大於 UTXO 本身價值的，搬了反而虧錢
        keep = [u for u in utxos if u["value"] > INPUT_WU[u["type"]] / 4 * rate]
        dust = len(utxos) - len(keep)
        by_addr: dict[str, list] = {}
        for u in keep:
            by_addr.setdefault(u["address"], []).append(u["type"])

        sep_fee = sum(vsize(tx_weight(types, [dest_type])) * rate for types in by_addr.values())
        all_types = [u["type"] for u in keep]
        cons_vb = vsize(tx_weight(all_types, [dest_type])) if keep else 0
        cons_txs = max(1, math.ceil(cons_vb / MAX_STANDARD_VB)) if keep else 0
        cons_fee = cons_vb * rate
        moved = sum(u["value"] for u in keep)
        rows.append({
            "key": key,
            "label": label,
            "rate": rate,
            "stress": key.startswith("stress"),
            "eta": eta(rate, mempool_blocks)["text"] if not key.startswith("stress") else "（假設情境）",
            "separate": {"txs": len(by_addr), "fee_sats": round(sep_fee), "fee_usd": _sats_to_usd(sep_fee, price_usd)},
            "consolidated": {"txs": cons_txs, "vsize": cons_vb, "fee_sats": round(cons_fee),
                             "fee_usd": _sats_to_usd(cons_fee, price_usd)},
            "moved_sats": moved,
            "fee_share": cons_fee / moved if moved else 0.0,
            "uneconomical_utxos": dust,
        })

    # 假設情境：這些 UTXO 若未來要用抗量子簽章花費
    base_wu = sum(INPUT_WU[u["type"]] for u in utxos) / len(utxos)
    hour = fees["hourFee"]
    pq = []
    for s in PQ_SCHEMES:
        wu = pq_input_wu(s["pk"], s["sig"])
        fee = vsize(tx_weight(["p2wpkh"] * len(utxos), [dest_type], input_wu_override=wu)) * hour
        pq.append({
            "name": s["name"],
            "input_vb": round(wu / 4, 1),
            "times_current": round(wu / base_wu, 1),
            "fee_sats_at_hour_rate": round(fee),
            "fee_usd": _sats_to_usd(fee, price_usd),
        })

    if len(by_addr_all := {u["address"] for u in utxos}) > 1:
        privacy = "合併成一筆交易最省手續費，但會讓外界知道這些地址屬於同一人；重視隱私時可以分開遷移。"
    else:
        privacy = None
    warnings += [ASSUMPTIONS[t] for t in sorted({u["type"] for u in utxos}) if t in ASSUMPTIONS]

    return {
        "ok": True,
        "dest_type": dest_type,
        "utxo_total": len(utxos),
        "address_count": len(by_addr_all),
        "total_sats": sum(u["value"] for u in utxos),
        "price_usd": price_usd,
        "rows": rows,
        "pq_scenarios": pq,
        "privacy_note": privacy,
        "warnings": warnings,
    }
