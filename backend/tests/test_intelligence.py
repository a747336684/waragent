"""§11.25 intel confidence + §11.5 source → confidence 映射。"""
from __future__ import annotations

import pytest

from app.domain.enums import IntelSource
from app.engine.intelligence import build_estimate, source_confidence


def test_source_confidence_table_matches_11_5():
    assert source_confidence(IntelSource.OWN) == 1.00
    assert source_confidence(IntelSource.PUBLIC) == 0.60
    assert source_confidence(IntelSource.BORDER) == 0.50
    assert source_confidence(IntelSource.RECON) == 0.85
    assert source_confidence(IntelSource.SECRET_MESSAGE) == 0.65
    assert source_confidence(IntelSource.BATTLE) == 0.80


def test_estimate_covers_truth_and_shrinks_with_confidence():
    truth = 1000.0
    own = build_estimate(
        observer_country_id="ast", subject_type="country", subject_id="ast",
        metric="manpower_mobilized", truth=truth,
        source=IntelSource.OWN, observed_turn=0,
    )
    assert own.estimated_min <= truth <= own.estimated_max
    assert own.estimated_max - own.estimated_min <= 220  # ±10%

    border = build_estimate(
        observer_country_id="ast", subject_type="region", subject_id="bor_capital",
        metric="industrial_output", truth=truth,
        source=IntelSource.BORDER, observed_turn=0,
    )
    assert border.estimated_min <= truth <= border.estimated_max
    # BORDER confidence 0.50 → ±50%，区间不得小于 OWN
    assert (border.estimated_max - border.estimated_min) > (
        own.estimated_max - own.estimated_min
    )


def test_source_confidence_confidence_property_matches_source():
    est = build_estimate(
        observer_country_id="ast", subject_type="country", subject_id="bor",
        metric="treasury", truth=500,
        source=IntelSource.PUBLIC, observed_turn=1,
    )
    assert est.confidence == pytest.approx(0.60)
    assert est.source is IntelSource.PUBLIC
