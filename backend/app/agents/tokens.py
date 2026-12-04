"""Token 估算（施工步骤 4）。"""
from __future__ import annotations


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = 0
    ascii_chars = 0
    for ch in text:
        code = ord(ch)
        if (
            0x4E00 <= code <= 0x9FFF
            or 0x3040 <= code <= 0x30FF
            or 0xAC00 <= code <= 0xD7A3
        ):
            cjk += 1
        else:
            ascii_chars += 1
    return int(cjk + (ascii_chars + 3) // 4)
