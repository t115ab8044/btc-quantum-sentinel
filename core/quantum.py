"""量子威脅情境：不同曝險類型在不同攻擊能力下的風險。

這裡的情境是「假設」，用來說明風險結構，不是預測量子電腦何時出現。
"""

SCENARIOS = [
    {
        "id": "slow",
        "name": "慢速量子攻擊",
        "detail": "量子電腦破解一把公鑰需要數小時到數天，只能攻擊長時間公開在鏈上的公鑰。",
    },
    {
        "id": "fast",
        "name": "快速量子攻擊",
        "detail": "量子電腦能在一筆交易等待確認的幾分鐘內破解公鑰，搶先發出轉走資金的交易。",
    },
]

# (曝險類型, 情境) → (風險, 說明)
MATRIX = {
    ("long", "slow"): ("high", "有風險：攻擊者有充足時間從公開的公鑰反推私鑰"),
    ("long", "fast"): ("high", "有風險"),
    ("protected", "slow"): ("low", "相對安全：公鑰只在花費時短暫公開"),
    ("protected", "fast"): ("medium", "花費時有風險：交易在記憶池等待的幾分鐘內可能被搶先"),
    ("exposed_empty", "slow"): ("info", "目前無資金；若再收款就會立刻變成長期曝險"),
    ("exposed_empty", "fast"): ("info", "同左"),
}

CLASS_LABELS = {
    "long": "長期曝險（公鑰已公開、有餘額）",
    "protected": "雜湊保護（公鑰未公開）",
    "exposed_empty": "已曝光但無餘額",
}

MITIGATIONS = [
    {"when": "現在就能做", "items": [
        "把長期曝險的資金遷移到全新、從未使用過的 P2WPKH 地址。",
        "養成「每個地址只收一次款、只花一次」的習慣，不重複使用地址。",
        "趁手續費低的時候遷移，避免未來大家同時搶著遷移時手續費飆升。",
    ]},
    {"when": "需要協定升級", "items": [
        "等比特幣採用抗量子輸出類型（例如 BIP-360 等仍在討論中的提案）後，再遷移到抗量子地址。",
        "快速量子攻擊只能靠協定層級的抗量子簽章解決，個人無法單獨防範。",
    ]},
]


def matrix_for(summary: dict) -> dict:
    by = summary["by_exposure"]
    rows = []
    for cls, label in CLASS_LABELS.items():
        cells = {}
        for s in SCENARIOS:
            risk, text = MATRIX[(cls, s["id"])]
            cells[s["id"]] = {"risk": risk, "text": text}
        rows.append({"class": cls, "label": label, "count": by[cls]["count"], "sats": by[cls]["sats"], "cells": cells})
    return {"scenarios": SCENARIOS, "rows": rows, "mitigations": MITIGATIONS}
