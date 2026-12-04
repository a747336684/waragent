"""档位与区间映射（§11.25）。"""
from __future__ import annotations

from typing import Tuple


def normalized_band(v: float) -> str:
    if v < 0.25:
        return "很低"
    if v < 0.45:
        return "偏低"
    if v < 0.65:
        return "中等"
    if v < 0.85:
        return "较高"
    return "很高"


def magnitude_band(ratio: float) -> str:
    if ratio >= 1.5:
        return "充裕"
    if ratio >= 0.8:
        return "尚可"
    if ratio >= 0.4:
        return "吃紧"
    return "告急"


def _weak_band(truth: float) -> str:
    if truth <= 0:
        return "未知"
    if truth < 1_000:
        return "弱"
    if truth < 10_000:
        return "中"
    return "强"


def confidence_interval(truth: float, confidence: float):
    if confidence >= 0.80:
        w = 0.10; label = "高可信"
    elif confidence >= 0.60:
        w = 0.25; label = "中等"
    elif confidence >= 0.40:
        w = 0.50; label = "粗估"
    else:
        return (None, None, _weak_band(truth))
    lo = max(0.0, truth * (1 - w))
    hi = truth * (1 + w) if truth >= 0 else truth * (1 - w)
    if hi < truth:
        hi = truth
    if lo > truth:
        lo = truth
    return (lo, hi, label)


def negotiation_band(pressure: float) -> str:
    if pressure < 0.35:
        return "低"
    if pressure <= 0.65:
        return "中"
    return "高"
