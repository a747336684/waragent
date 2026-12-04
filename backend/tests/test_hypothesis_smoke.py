"""Hypothesis 接入冒烟测试（施工步骤 1）。

仅验证 Hypothesis 已安装且可运行，不包含业务领域不变量。
"""
from __future__ import annotations

import pytest

pytest.importorskip("hypothesis", reason="requires hypothesis")
from hypothesis import given
from hypothesis import strategies as st


@given(st.integers(min_value=0, max_value=10_000))
def test_non_negative_integer_stays_non_negative(n: int) -> None:
    """占位性质测试：非负整数加一仍为正。"""
    assert n + 1 > 0
