# -*- coding: utf-8 -*-
"""Defect Y regression: battles fallback path must still redact enemy multipliers.

Background (spec 11.25 / 11.28): in COUNTRY_VIEW, enemy BattleInputs multipliers
must be absent entirely (key not present), never merely blanked.

GET /wars/{war_id} parses each stored battle payload with Battle.model_validate_json.
When that validation fails (legacy / structurally drifted archive rows), the route
falls back to the raw dict. That fallback used to bypass viewpoint projection and
returned the full payload -- leaking every enemy multiplier. redact_raw_battle now
enforces the same contract as project_battle on that path.
"""
from __future__ import annotations

from app.api._projections import (
    _ATTACKER_SAFE_INPUT_KEYS,
    _DEFENDER_SAFE_INPUT_KEYS,
    redact_raw_battle,
)


def _raw_battle() -> dict:
    return {
        "id": "b1",
        "war_id": "w1",
        "front_id": "f1",
        "attacker_countries": ["asteria"],
        "defender_countries": ["borea"],
        "inputs": {
            "committed_troops": 500,
            "attack_power": 1200.0,
            "intelligence_factor": 1.0,
            "surprise_bonus": 0.05,
            "operation_factor": 1.0,
            "defending_troops": 300,
            "defense_power": 900.0,
            "posture_factor": 1.08,
            "terrain_factor": 1.2,
            "fortification_factor": 1.3,
        },
    }


def test_fallback_attacker_view_hides_every_defender_multiplier():
    out = redact_raw_battle(_raw_battle(), "asteria")
    for key in _DEFENDER_SAFE_INPUT_KEYS:
        assert key not in out["inputs"], f"{key} leaked to attacker view"
    assert out["inputs"]["attack_power"] == 1200.0
    assert out["inputs"]["committed_troops"] == 500


def test_fallback_defender_view_hides_every_attacker_multiplier():
    out = redact_raw_battle(_raw_battle(), "borea")
    for key in _ATTACKER_SAFE_INPUT_KEYS:
        assert key not in out["inputs"], f"{key} leaked to defender view"
    assert out["inputs"]["defense_power"] == 900.0
    assert out["inputs"]["fortification_factor"] == 1.3


def test_fallback_without_viewer_strips_inputs_entirely():
    out = redact_raw_battle(_raw_battle(), None)
    assert "inputs" not in out
    assert out["war_id"] == "w1"


def test_fallback_third_party_viewer_gets_defender_key_set_only():
    """A non-participant is not an attacker, so it must not receive attacker multipliers."""
    out = redact_raw_battle(_raw_battle(), "caldera")
    for key in _ATTACKER_SAFE_INPUT_KEYS:
        assert key not in out["inputs"], f"{key} leaked to third party"


def test_fallback_marks_redaction_with_note():
    out = redact_raw_battle(_raw_battle(), "asteria")
    assert out["inputs"]["note"] == "敌方倍率仅上帝视角可见"


def test_fallback_does_not_mutate_input_payload():
    raw = _raw_battle()
    redact_raw_battle(raw, "asteria")
    assert "defense_power" in raw["inputs"], "caller payload was mutated"
    assert len(raw["inputs"]) == 10


def test_fallback_tolerates_missing_or_malformed_inputs():
    no_inputs = {"id": "b2", "war_id": "w1", "attacker_countries": ["asteria"]}
    assert redact_raw_battle(no_inputs, "asteria") == no_inputs

    bad_inputs = {"id": "b3", "war_id": "w1", "attacker_countries": ["asteria"],
                  "inputs": "not-a-dict"}
    assert redact_raw_battle(bad_inputs, "asteria")["inputs"] == "not-a-dict"


def test_fallback_missing_attacker_list_defaults_to_defender_key_set():
    raw = _raw_battle()
    del raw["attacker_countries"]
    out = redact_raw_battle(raw, "asteria")
    for key in _ATTACKER_SAFE_INPUT_KEYS:
        assert key not in out["inputs"]
