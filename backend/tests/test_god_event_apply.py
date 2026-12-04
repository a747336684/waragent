"""Defect-X regression: RESOURCE_DISCOVERY and INTEL_LEAK god events
must apply real effects to Country fields (not silently no-op).

Previous bug: _TEMPLATE_EFFECTS mapped these templates to fields that don't
exist on Country model (industrial_output_boost_per_region, intel_confidence_penalty),
so apply_god_events silently skipped them.

Fix: remapped to Country.industry (+) and Country.stability (-) respectively,
added elif branch for 'industry' in apply_god_events.
"""
from __future__ import annotations

from app.api._god_events import apply_god_events, _TEMPLATE_EFFECTS
from app.domain.enums import GodEventTemplate


class _FakeCountry:
    def __init__(self, industry=0.50, stability=0.80, treasury=1000,
                 food_stock=5000, diplomatic_reputation=0.70):
        self.industry = industry
        self.stability = stability
        self.treasury = treasury
        self.food_stock = food_stock
        self.diplomatic_reputation = diplomatic_reputation


# ---------------------------------------------------------------- RESOURCE_DISCOVERY
def test_resource_discovery_low_boosts_industry():
    c = _FakeCountry(industry=0.50)
    log = apply_god_events(
        [{"template": "RESOURCE_DISCOVERY", "target_ids": ["a"], "magnitude": "low"}],
        {"a": c},
    )
    assert log, "RESOURCE_DISCOVERY must produce a log entry"
    assert abs(c.industry - 0.53) < 1e-9, f"Expected 0.53, got {c.industry}"


def test_resource_discovery_high_boosts_industry():
    c = _FakeCountry(industry=0.50)
    apply_god_events(
        [{"template": "RESOURCE_DISCOVERY", "target_ids": ["a"], "magnitude": "high"}],
        {"a": c},
    )
    assert abs(c.industry - 0.65) < 1e-9, f"Expected 0.65, got {c.industry}"


def test_resource_discovery_clamps_industry_at_1():
    c = _FakeCountry(industry=0.95)
    apply_god_events(
        [{"template": "RESOURCE_DISCOVERY", "target_ids": ["a"], "magnitude": "high"}],
        {"a": c},
    )
    assert c.industry == 1.0, f"Expected 1.0 (clamp), got {c.industry}"


# ---------------------------------------------------------------- INTEL_LEAK
def test_intel_leak_medium_reduces_stability():
    c = _FakeCountry(stability=0.80)
    log = apply_god_events(
        [{"template": "INTEL_LEAK", "target_ids": ["a"], "magnitude": "medium"}],
        {"a": c},
    )
    assert log, "INTEL_LEAK must produce a log entry"
    assert abs(c.stability - 0.70) < 1e-9, f"Expected 0.70, got {c.stability}"


def test_intel_leak_clamps_stability_at_0():
    c = _FakeCountry(stability=0.05)
    apply_god_events(
        [{"template": "INTEL_LEAK", "target_ids": ["a"], "magnitude": "high"}],
        {"a": c},
    )
    assert c.stability == 0.0, f"Expected 0.0 (clamp), got {c.stability}"


# ---------------------------------------------------------------- all templates produce effects
def test_all_seven_god_event_templates_produce_log_entries():
    """Every template must produce at least one log entry (no silent no-ops)."""
    for template in GodEventTemplate:
        c = _FakeCountry()
        log = apply_god_events(
            [{"template": template.value, "target_ids": ["a"], "magnitude": "medium"}],
            {"a": c},
        )
        assert log, (
            f"Template {template.value!r} produced no log entry -- silent no-op detected"
        )
