"""真实模型人格 A/B 预设的完整性与严格对照契约。"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import yaml

from app.scenarios.loader import load_scenario


REPO_ROOT = Path(__file__).resolve().parents[2]
CONTROL_PATH = REPO_ROOT / "scenarios" / "persona_ab_asteria_finance_stability.yaml"
VARIANT_PATH = REPO_ROOT / "scenarios" / "persona_ab_asteria_finance_trade.yaml"
TARGET_PATH = ("courts", "asteria", "seats", "FINANCE_MINISTER", "persona")
SCENARIO_METADATA = ("scenario_id", "name", "description")


def _raw(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _target(source: dict) -> dict:
    node = source
    for key in TARGET_PATH:
        node = node[key]
    return node


def test_persona_ab_preset_files_are_loadable_complete_court_worlds() -> None:
    for path in (CONTROL_PATH, VARIANT_PATH):
        loaded = load_scenario(path).scenario
        assert loaded.court_enabled is True
        assert loaded.random_seed == 20260728
        assert loaded.max_turns == 50
        assert set(loaded.courts) == {country.id for country in loaded.countries}


def test_persona_ab_presets_only_swap_asteria_finance_persona() -> None:
    control = _raw(CONTROL_PATH)
    variant = _raw(VARIANT_PATH)

    assert control["random_seed"] == variant["random_seed"] == 20260728
    assert control["max_turns"] == variant["max_turns"] == 50
    assert control["court_enabled"] is variant["court_enabled"] is True

    control_persona = _target(control)
    variant_persona = _target(variant)
    assert control_persona == {
        "persona_id": "asteria_fin_00_p",
        "beliefs": [
            {"key": "fiscal_stability", "value": 0.85},
            {"key": "revenue_maximization", "value": 0.7},
        ],
        "temperament_tags": ["prudent", "analytical"],
        "obsession_belief_key": "fiscal_stability",
        "obsession_strength": 0.5,
    }
    assert variant_persona == {
        "persona_id": "asteria_fin_00_trade_priority_ab_p",
        "beliefs": [
            {"key": "trade_priority", "value": 0.95},
            {"key": "reserve_building", "value": 0.86},
        ],
        "temperament_tags": ["ambitious", "risk_aware"],
        "obsession_belief_key": "trade_priority",
        "obsession_strength": 0.9,
    }

    # 场景名称/说明/ID 标识哪一组；去掉它们以及唯一许可变化的人格后，
    # 两份 YAML 必须逐值一致。由此防止“对照组”不慎同时改了种子、地图或另一席人物。
    normalized_control = deepcopy(control)
    normalized_variant = deepcopy(variant)
    for field in SCENARIO_METADATA:
        normalized_control.pop(field)
        normalized_variant.pop(field)
    _target(normalized_control).clear()
    _target(normalized_variant).clear()
    assert normalized_control == normalized_variant
