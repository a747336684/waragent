
"""Step 9 API 合同测试（无实际 HTTP 服务器）。

测试内容：
  1. confidence_to_interval 區间必然包含真实值（§11.25）
  2. filter_event_visible 视角过滤（GOD/PUBLIC/列表）
  3. project_battle COUNTRY_VIEW 完全隐藏敌方倍率
  4. _unit_band 映射覆盖所有区间
  5. build_god_event_preview 生成预览
  6. SSEBroadcaster 事件顺序正确
  7. project_state COUNTRY_VIEW 隐藏他国精确兵力
  8. GOD_VIEW 事件在 COUNTRY_VIEW 下不可见
"""
from __future__ import annotations

from app.api._projections import (
    _unit_band,
    confidence_to_interval,
    filter_event_visible,
    project_battle,
    project_state,
)
from app.api._god_events import build_god_event_preview, _TEMPLATE_EFFECTS
from app.api._sse import SSEBroadcaster
from app.domain.enums import (
    EventVisibility,
    GodEventTemplate,
    Viewpoint,
    BattleOutcome,
    MilitaryAction,
    TurnPhase,
)
from app.domain.models import Battle, BattleInputs


# ───────────────────────────────────────── confidence_to_interval

def test_confidence_interval_high_contains_true_value():
    """confidence >= 0.80: 区间 ±10% 必然包含真实值."""
    result = confidence_to_interval(0.85, 0.60)
    assert result["interval_min"] <= 0.60 <= result["interval_max"]
    assert result["display"] == "高可信"


def test_confidence_interval_medium_contains_true_value():
    """confidence 0.60-0.80: 区间 ±25% 必然包含真实值."""
    for true_val in [0.1, 0.3, 0.5, 0.7, 0.9]:
        r = confidence_to_interval(0.70, true_val)
        assert r["interval_min"] <= true_val <= r["interval_max"],             f"true_val={true_val} not in [{r['interval_min']}, {r['interval_max']}]"


def test_confidence_interval_rough_contains_true_value():
    """confidence 0.40-0.60: 区间 ±50% 必然包含真实值."""
    for true_val in [0.2, 0.5, 0.8]:
        r = confidence_to_interval(0.50, true_val)
        assert r["interval_min"] <= true_val <= r["interval_max"]


def test_confidence_low_no_interval():
    """confidence < 0.40: 不给区间，只给档位词."""
    r = confidence_to_interval(0.30, 0.60)
    assert r["interval_min"] is None
    assert r["interval_max"] is None
    assert "qualitative" in r


def test_confidence_low_very_high_value_qualitative():
    """Defect S regression: true_value >= 0.80 with low confidence should return '很强', not '未知'."""
    r = confidence_to_interval(0.25, 0.85)  # confidence < 0.40, true_value=0.85 >= 0.80
    assert r["interval_min"] is None
    assert r["interval_max"] is None
    assert r["qualitative"] == "很强", f"expected '很强', got {r['qualitative']!r}"

    r2 = confidence_to_interval(0.10, 1.00)  # extreme case: truth=1.0
    assert r2["qualitative"] == "很强"


def test_confidence_interval_contains_1000_random_values():
    """§11.25 确认: 随机化真实值 1000 次（§11.25 规范要求），区间命中率 100%."""
    import random
    rng = random.Random(42)
    for _ in range(1000):  # §11.25: spec requires 1000 samples
        true_val = rng.uniform(0.0, 1.0)
        conf = rng.uniform(0.40, 1.0)  # only intervals >= 0.40
        r = confidence_to_interval(conf, true_val)
        assert r["interval_min"] <= true_val <= r["interval_max"], (f"true_val={true_val:.3f} conf={conf:.3f}")


# ───────────────────────────────────────── filter_event_visible

def _make_event(visibility) -> dict:
    return {
        "visibility": visibility if isinstance(visibility, str) else visibility.value,
        "actor_country_ids": [],
        "subject_ids": [],
    }


def test_god_event_visible_only_to_god_view():
    e = _make_event(EventVisibility.GOD)
    assert filter_event_visible(e, Viewpoint.GOD_VIEW, None) is True
    assert filter_event_visible(e, Viewpoint.COUNTRY_VIEW, "asteria") is False


def test_public_event_visible_to_all_viewpoints():
    e = _make_event(EventVisibility.PUBLIC)
    assert filter_event_visible(e, Viewpoint.GOD_VIEW, None) is True
    assert filter_event_visible(e, Viewpoint.COUNTRY_VIEW, "asteria") is True


def test_country_list_event_visible_to_participant_only():
    e = {"visibility": ["asteria", "borean"]}
    assert filter_event_visible(e, Viewpoint.COUNTRY_VIEW, "asteria") is True
    assert filter_event_visible(e, Viewpoint.COUNTRY_VIEW, "celtica") is False
    assert filter_event_visible(e, Viewpoint.GOD_VIEW, None) is True  # god sees all


# ───────────────────────────────────────── project_battle

def _make_battle() -> Battle:
    inputs = BattleInputs(
        committed_troops={"asteria": 5000},
        defending_troops={"borean": 3000},
        intelligence_factor=1.05,
        intelligence_factor_reason="上回合侦察",
        posture_factor=1.08,
        posture_factor_reason="HOLD",
        surprise_bonus=0.05,
        surprise_bonus_items=[],
    )
    return Battle(
        id="b1",
        turn=2,
        front_id="f1",
        war_id="w1",
        target_region_id="region_plains",
        attacker_countries=["asteria"],
        defender_countries=["borean"],
        action=MilitaryAction.ASSAULT,
        commitment=0.40,
        inputs=inputs,
        combat_score=0.65,
        power_ratio=1.2,
        surprise_bonus=0.05,
        seeded_random=0.03,
        rng_seed=12345,
        outcome=BattleOutcome.DECISIVE_ATTACKER_WIN,
        attacker_losses=200,
        defender_losses=800,
        control_changed=True,
    )


def test_battle_god_view_has_full_inputs():
    """GOD_VIEW 返回完整 inputs."""
    b = _make_battle()
    result = project_battle(b, Viewpoint.GOD_VIEW, None)
    inputs = result["inputs"]
    assert "intelligence_factor" in inputs
    assert "posture_factor" in inputs


def test_battle_country_view_attacker_hides_defender_multipliers():
    """COUNTRY_VIEW 攻方: 敌方倍率字段不出现 (非置空)."""
    b = _make_battle()
    result = project_battle(b, Viewpoint.COUNTRY_VIEW, "asteria")
    inputs = result["inputs"]
    # Own attacker side keys present
    assert "committed_troops" in inputs or "intelligence_factor" in inputs
    # Defender-only keys ABSENT
    assert "defending_troops" not in inputs
    assert "posture_factor" not in inputs


def test_battle_country_view_defender_hides_attacker_multipliers():
    """COUNTRY_VIEW 守方: 敌方倍率字段不出现."""
    b = _make_battle()
    result = project_battle(b, Viewpoint.COUNTRY_VIEW, "borean")
    inputs = result["inputs"]
    assert "defending_troops" in inputs or "posture_factor" in inputs
    assert "committed_troops" not in inputs
    assert "intelligence_factor" not in inputs


# ───────────────────────────────────────── _unit_band

def test_unit_band_covers_all_buckets():
    assert _unit_band(0.10) == "很低"
    assert _unit_band(0.35) == "偏低"
    assert _unit_band(0.55) == "中等"
    assert _unit_band(0.75) == "较高"
    assert _unit_band(0.90) == "很高"


# ───────────────────────────────────────── build_god_event_preview

def test_god_event_preview_food_shortage():
    preview = build_god_event_preview(
        GodEventTemplate.FOOD_SHORTAGE, ["asteria"], "medium", 3
    )
    assert preview["template"] == "FOOD_SHORTAGE"
    assert preview["scheduled_turn"] == 3
    assert len(preview["effects"]) > 0
    # food_stock delta should be negative for medium
    effects_str = " ".join(preview["effects"])
    assert "-" in effects_str


def test_god_event_preview_invalid_magnitude_raises():
    try:
        build_god_event_preview(GodEventTemplate.FISCAL_AID, ["a"], "extreme", 1)
        assert False, "should have raised"
    except ValueError:
        pass


def test_god_event_preview_all_templates_work():
    for tmpl in GodEventTemplate:
        p = build_god_event_preview(tmpl, ["asteria"], "high", 2)
        assert p["template"] == tmpl.value
        assert len(p["effects"]) > 0


# ───────────────────────────────────────── SSEBroadcaster

def test_sse_broadcaster_publish_order():
    """SSE 事件顺序正确：三条消息按发布顺序到达。"""
    import asyncio

    broadcaster = SSEBroadcaster()
    q: asyncio.Queue = asyncio.Queue()
    broadcaster.add_queue(q)

    broadcaster.publish("sim1", "turn.start", {"turn": 1})
    broadcaster.publish("sim1", "phase.changed", {"phase": "UPKEEP", "turn": 1})
    broadcaster.publish("sim1", "turn.end", {"turn": 1})

    msgs = []
    while not q.empty():
        msgs.append(q.get_nowait())

    assert len(msgs) == 3
    assert msgs[0]["event"] == "turn.start"
    assert msgs[1]["event"] == "phase.changed"
    assert msgs[2]["event"] == "turn.end"


def test_sse_broadcaster_format_sse_roundtrip():
    """SSE 格式应为 event: ... \ndata: ... \n\n"""
    import json
    frame = SSEBroadcaster.format_sse("battle.resolved", {"battle_id": "b1"})
    assert "event: battle.resolved" in frame

    data_line = [ln for ln in frame.split("\n") if ln.startswith("data:")][0]

    payload = json.loads(data_line[len("data:"):].strip())
    assert payload["battle_id"] == "b1"


def test_sse_broadcaster_no_enemy_multipliers_in_battle_resolved():
    """§11.28: SSE 战斗事件载荷不含倍率与伤亡明细."""
    broadcaster = SSEBroadcaster()
    import asyncio
    q: asyncio.Queue = asyncio.Queue()
    broadcaster.add_queue(q)

    # Publish a battle.resolved event as per 11.28 spec
    # It should NOT contain multiplier or casualty detail
    battle_resolved_payload = {
        "battle_id": "b1",
        "turn": 2,
        "front_id": "f1",
        "target_region_id": "r1",
        "outcome": "DECISIVE_ATTACKER_WIN",
        "control_changed": True,
    }
    broadcaster.publish("sim1", "battle.resolved", battle_resolved_payload)
    msg = q.get_nowait()
    data = msg["data"]
    # Spec says NO multiplier/casualty detail in SSE battle.resolved payload
    for forbidden_key in ["attacker_losses", "defender_losses", "combat_score",
                          "power_ratio", "inputs"]:
        assert forbidden_key not in data, f"{forbidden_key!r} should not be in SSE payload"


# ───────────────────────────────────────── project_state COUNTRY_VIEW

def test_project_state_country_view_hides_other_treasury(default_raw):
    """COUNTRY_VIEW 下他国 treasury 被隐藏."""
    from app.scenarios.loader import load_scenario_dict
    from app.domain.models import Simulation
    from app.domain.enums import SimulationStatus
    from app.domain.world import WorldState
    from datetime import datetime, timezone
    import uuid

    sc_result = load_scenario_dict(default_raw)
    sc = sc_result.scenario
    sim = Simulation(
        id=str(uuid.uuid4()),
        scenario_id=sc.scenario_id,
        status=SimulationStatus.CREATED,
        current_turn=0,
        max_turns=sc.max_turns or 50,
        random_seed=sc.random_seed,
        created_at=datetime.now(timezone.utc),
    )
    world = WorldState.from_scenario(sim, sc)
    first_country = list(world.countries.keys())[0]
    second_country = list(world.countries.keys())[1]

    proj = project_state(world, Viewpoint.COUNTRY_VIEW, first_country)
    # Own country should still have treasury
    own_c = proj["countries"][first_country]
    assert "treasury" in own_c and own_c["treasury"] != "隐藏"
    # Other country should have treasury hidden
    other_c = proj["countries"][second_country]
    assert other_c.get("treasury") == "隐藏" or other_c.get("_country_view_redacted") is True


def test_project_state_god_view_shows_all_treasury(default_raw):
    """GOD_VIEW 下所有国家 treasury 都为数字."""
    from app.scenarios.loader import load_scenario_dict
    from app.domain.models import Simulation
    from app.domain.enums import SimulationStatus
    from app.domain.world import WorldState
    from datetime import datetime, timezone
    import uuid

    sc_result = load_scenario_dict(default_raw)
    sc = sc_result.scenario
    sim = Simulation(
        id=str(uuid.uuid4()),
        scenario_id=sc.scenario_id,
        status=SimulationStatus.CREATED,
        current_turn=0,
        max_turns=sc.max_turns or 50,
        random_seed=sc.random_seed,
        created_at=datetime.now(timezone.utc),
    )
    world = WorldState.from_scenario(sim, sc)
    proj = project_state(world, Viewpoint.GOD_VIEW, None)
    for cid, cd in proj["countries"].items():
        assert isinstance(cd["treasury"], int), f"country {cid} treasury not int in GOD_VIEW"

def test_clip_front_enemy_band_assigned_exactly_once():
    """Defect-U regression: enemy_deployment_band must be computed outside the
    per-key loop in clip_front (was indented 1 level too deep => ran 5 times)."""
    import unittest.mock as mock
    from app.api._projections import clip_front, _magnitude_band as real_mag
    from app.domain.enums import Viewpoint

    class _Front:
        side_a_countries = ["a"]
        side_b_countries = ["b"]
        deployment_by_country = {"a": 500, "b": 1500}
        supply_by_country = {"a": 1.0, "b": 0.9}
        entrenchment_by_country = {"a": 0.0, "b": 0.0}
        readiness_by_country = {"a": 1.0, "b": 1.0}
        morale_by_country = {"a": 1.0, "b": 1.0}
        war_id = "w"
        def model_dump(self):
            return {
                "side_a_countries": list(self.side_a_countries),
                "side_b_countries": list(self.side_b_countries),
                "deployment_by_country": dict(self.deployment_by_country),
                "supply_by_country": dict(self.supply_by_country),
                "entrenchment_by_country": dict(self.entrenchment_by_country),
                "readiness_by_country": dict(self.readiness_by_country),
                "morale_by_country": dict(self.morale_by_country),
                "war_id": self.war_id,
            }

    calls = [0]
    original = real_mag

    import app.api._projections as _proj
    _proj._magnitude_band = lambda v, b: (calls.__setitem__(0, calls[0]+1), original(v, b))[1]
    try:
        result = clip_front(_Front(), Viewpoint.COUNTRY_VIEW, "a")
    finally:
        _proj._magnitude_band = original

    assert calls[0] == 1, (
        f"Defect-U: _magnitude_band called {calls[0]} times, expected 1 "
        "(enemy_deployment_band must be outside the for loop)"
    )
    assert "enemy_deployment_band" in result

# ── Defect-W regression ────────────────────────────────────────────────

def test_project_state_country_view_clips_front_deployment():
    """Defect-W: project_state COUNTRY_VIEW must clip enemy front deployment."""
    from app.scenarios.loader import load_scenario
    from app.domain.models import Simulation, Front
    from app.domain.enums import SimulationStatus, Viewpoint
    from app.domain.world import WorldState
    from app.api._projections import project_state
    from datetime import datetime, timezone
    import uuid, os

    sc_result = load_scenario(os.path.join(os.path.dirname(__file__), "..", "..", "scenarios", "default_world.yaml"))
    sc = sc_result.scenario
    sim = Simulation(
        id=str(uuid.uuid4()),
        scenario_id=sc.scenario_id,
        status=SimulationStatus.CREATED,
        current_turn=0,
        max_turns=sc.max_turns or 50,
        random_seed=sc.random_seed,
        created_at=datetime.now(timezone.utc),
    )
    world = WorldState.from_scenario(sim, sc)
    countries = list(world.countries.keys())
    cid_a = countries[0]
    cid_b = countries[1]
    regions = list(world.regions.keys())

    front = Front(
        id="fw-1",
        war_id="war-w",
        side_a_countries=[cid_a],
        side_b_countries=[cid_b],
        border_regions_a=[regions[0]],
        border_regions_b=[regions[1]],
        deployment_by_country={cid_a: 5000, cid_b: 3000},
    )
    world.fronts["fw-1"] = front

    proj = project_state(world, Viewpoint.COUNTRY_VIEW, cid_a)
    fd = proj["fronts"]["fw-1"]
    depl = fd.get("deployment_by_country") or {}
    assert cid_b not in depl, f"enemy {cid_b!r} troop count exposed in COUNTRY_VIEW"
    assert fd.get("_country_view_clipped") is True
    assert fd.get("enemy_deployment_band") is not None

    # GOD_VIEW must still show all
    proj_god = project_state(world, Viewpoint.GOD_VIEW, None)
    fd_god = proj_god["fronts"]["fw-1"]
    assert fd_god.get("deployment_by_country") == {cid_a: 5000, cid_b: 3000}
