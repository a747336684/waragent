"""§11.25 档位与区间映射。"""
from __future__ import annotations

import pytest

from app.agents.bands import (
    confidence_interval,
    magnitude_band,
    negotiation_band,
    normalized_band,
)


def test_normalized_band_boundaries():
    assert normalized_band(0.00) == "很低"
    assert normalized_band(0.24) == "很低"
    assert normalized_band(0.25) == "偏低"
    assert normalized_band(0.44) == "偏低"
    assert normalized_band(0.45) == "中等"
    assert normalized_band(0.64) == "中等"
    assert normalized_band(0.65) == "较高"
    assert normalized_band(0.84) == "较高"
    assert normalized_band(0.85) == "很高"
    assert normalized_band(1.00) == "很高"


def test_magnitude_band_thresholds():
    assert magnitude_band(2.0) == "充裕"
    assert magnitude_band(1.5) == "充裕"
    assert magnitude_band(1.0) == "尚可"
    assert magnitude_band(0.8) == "尚可"
    assert magnitude_band(0.5) == "吃紧"
    assert magnitude_band(0.4) == "吃紧"
    assert magnitude_band(0.1) == "告急"
    assert magnitude_band(0.0) == "告急"


def test_negotiation_band():
    assert negotiation_band(0.0) == "低"
    assert negotiation_band(0.34) == "低"
    assert negotiation_band(0.35) == "中"
    assert negotiation_band(0.65) == "中"
    assert negotiation_band(0.66) == "高"


def test_confidence_interval_high_confidence_within_10_percent():
    lo, hi, label = confidence_interval(truth=100.0, confidence=0.90)
    assert label == "高可信"
    assert lo == pytest.approx(90.0)
    assert hi == pytest.approx(110.0)
    assert lo <= 100.0 <= hi


def test_confidence_interval_medium():
    lo, hi, label = confidence_interval(truth=200.0, confidence=0.70)
    assert label == "中等"
    assert lo == pytest.approx(150.0)
    assert hi == pytest.approx(250.0)


def test_confidence_interval_coarse():
    lo, hi, label = confidence_interval(truth=50.0, confidence=0.50)
    assert label == "粗估"
    assert lo == pytest.approx(25.0)
    assert hi == pytest.approx(75.0)


def test_confidence_interval_low_returns_band_only():
    lo, hi, label = confidence_interval(truth=15000, confidence=0.30)
    assert lo is None and hi is None
    assert label in {"弱", "中", "强", "未知"}
