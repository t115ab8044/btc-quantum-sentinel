"""比特幣地址解析：驗證校驗碼並判斷地址類型。

支援 Base58Check（P2PKH、P2SH）與 Bech32／Bech32m（SegWit v0、Taproot），
校驗碼演算法依 BIP-173 與 BIP-350 的參考實作。
"""
import hashlib

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
BECH32M_CONST = 0x2BC830A3

# Base58 版本位元組 → (網路, 類型)
B58_VERSIONS = {
    0x00: ("mainnet", "p2pkh"),
    0x05: ("mainnet", "p2sh"),
    0x6F: ("testnet", "p2pkh"),
    0xC4: ("testnet", "p2sh"),
}
HRP_NETWORK = {"bc": "mainnet", "tb": "testnet"}

TYPE_LABELS = {
    "p2pkh": "P2PKH（傳統地址，1 開頭）",
    "p2sh": "P2SH（腳本地址，3 開頭）",
    "p2wpkh": "P2WPKH（原生隔離見證）",
    "p2wsh": "P2WSH（隔離見證腳本）",
    "p2tr": "P2TR（Taproot）",
    "witness_unknown": "未知版本的隔離見證地址",
}


class AddressError(ValueError):
    pass


def _b58decode_check(s: str) -> bytes:
    n = 0
    for ch in s:
        i = B58.find(ch)
        if i < 0:
            raise AddressError(f"含有 Base58 不允許的字元「{ch}」")
        n = n * 58 + i
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    raw = b"\x00" * (len(s) - len(s.lstrip("1"))) + raw
    if len(raw) < 5:
        raise AddressError("長度不正確")
    payload, checksum = raw[:-4], raw[-4:]
    if hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4] != checksum:
        raise AddressError("校驗碼錯誤，地址可能打錯字")
    return payload


def _polymod(values) -> int:
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        b = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (b >> i) & 1 else 0
    return chk


def _hrp_expand(hrp: str) -> list[int]:
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _convertbits(data, frombits, tobits):
    acc = bits = 0
    ret = []
    maxv = (1 << tobits) - 1
    max_acc = (1 << (frombits + tobits - 1)) - 1
    for value in data:
        acc = ((acc << frombits) | value) & max_acc
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            ret.append((acc >> bits) & maxv)
    if bits >= frombits or ((acc << (tobits - bits)) & maxv):
        return None
    return ret


def _decode_segwit(addr: str) -> tuple[str, int, bytes]:
    if addr.lower() != addr and addr.upper() != addr:
        raise AddressError("Bech32 地址不能大小寫混用")
    addr = addr.lower()
    pos = addr.rfind("1")
    if pos < 1 or pos + 7 > len(addr) or len(addr) > 90:
        raise AddressError("Bech32 格式不正確")
    hrp = addr[:pos]
    if hrp not in HRP_NETWORK:
        raise AddressError(f"不認得的網路前綴「{hrp}」")
    try:
        data = [BECH32_CHARSET.index(c) for c in addr[pos + 1:]]
    except ValueError:
        raise AddressError("含有 Bech32 不允許的字元") from None
    const = _polymod(_hrp_expand(hrp) + data)
    spec = "bech32" if const == 1 else "bech32m" if const == BECH32M_CONST else None
    if spec is None:
        raise AddressError("校驗碼錯誤，地址可能打錯字")
    data = data[:-6]
    if not data:
        raise AddressError("地址沒有內容")
    version = data[0]
    program = _convertbits(data[1:], 5, 8)
    if version > 16 or program is None or not 2 <= len(program) <= 40:
        raise AddressError("見證程式格式不正確")
    if version == 0 and len(program) not in (20, 32):
        raise AddressError("SegWit v0 的長度不正確")
    if (version == 0) != (spec == "bech32"):
        raise AddressError("校驗碼版本與見證版本不符")
    return hrp, version, bytes(program)


def parse(address: str) -> dict:
    """回傳 {address, network, type, label}；格式錯誤時丟出 AddressError。"""
    a = address.strip()
    if not a:
        raise AddressError("地址是空的")
    if a[:3].lower() in ("bc1", "tb1"):
        hrp, version, program = _decode_segwit(a)
        if version == 0:
            t = "p2wpkh" if len(program) == 20 else "p2wsh"
        elif version == 1 and len(program) == 32:
            t = "p2tr"
        else:
            t = "witness_unknown"
        return {"address": a.lower(), "network": HRP_NETWORK[hrp], "type": t, "label": TYPE_LABELS[t]}
    payload = _b58decode_check(a)
    if len(payload) != 21 or payload[0] not in B58_VERSIONS:
        raise AddressError("不是比特幣地址（版本位元組或長度不符）")
    network, t = B58_VERSIONS[payload[0]]
    return {"address": a, "network": network, "type": t, "label": TYPE_LABELS[t]}


# mempool.space 的 scriptpubkey_type → 本模組的類型名稱
ESPLORA_TYPE = {
    "p2pkh": "p2pkh",
    "p2sh": "p2sh",
    "v0_p2wpkh": "p2wpkh",
    "v0_p2wsh": "p2wsh",
    "v1_p2tr": "p2tr",
}
