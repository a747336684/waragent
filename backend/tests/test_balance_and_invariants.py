"""验收项补测：11.13 平衡自检、11.7 顺序不变性、手术11.4 撤退临界、
11.12 RAID_SUPPLY 不叠加、11.14 常量只靠 YAML 注入。
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.enums import (
    BattleOutcome, EventDomain, MilitaryAction, TurnPhase,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.models import Front, Simulation
from app.domain.world import WorldState
from app.engine.combat import apply_combat
from app.scenarios.balance import (
    MAX_INCOME_SPREAD, default_scenario_path, format_report, run_balance_check,
)
from app.scenarios.loader import load_scenario, load_scenario_text

from ._step8_helpers import bare_world, country, make_war, region


def _mil(cid, action, *, target=None, commitment=None) -> TurnCommandSet:
    return TurnCommandSet(
        turn=1, country_id=cid,
        military=MilitaryCommand(action=action, target_id=target, commitment=commitment),
        diplomatic=[], source_agent_call_id="test",
    )


# ============================================================ 11.13 平衡自检
def test_default_scenario_passes_balance_self_check():
    """默认场景全 HOLD 50 回合：无 fiscal_crisis、无 famine、收入极差 ≤3×。"""
    report = run_balance_check()
    assert report.turns == 50
    assert report.famine_events == [], f"出现饥荒：{report.famine_events[:5]}"
    assert report.fiscal_crisis_events == [], (
        f"出现财政危机：{report.fiscal_crisis_events[:5]}"
    )
    assert report.income_spread <= MAX_INCOME_SPREAD
    assert report.ok, report.violations
    # 不得出现负值存量
    assert all(v >= 0 for v in report.treasury_by_country.values())
    assert all(v >= 0 for v in report.food_by_country.values())


def test_balance_report_formatting_and_default_path():
    report = run_balance_check(turns=3)
    text = format_report(report)
    assert "RESULT: OK" in text
    assert "收入极差" in text
    source = default_scenario_path()
    assert source.exists()
    repo_root = Path(__file__).resolve().parents[2]
    assert source == repo_root / "scenarios" / "default_world.yaml"
    generated = repo_root / "backend" / "app" / "scenarios" / "default_world.yaml"
    assert generated.read_bytes() == source.read_bytes()


def test_balance_check_flags_violation_when_scenario_is_starved():
    """自检脚本必须真的会报错：把粮食产出调为 0 后应出现 famine 违约项。"""
    import yaml

    raw = yaml.safe_load(default_scenario_path().read_text(encoding="utf-8"))
    for reg in raw["regions"]:
        reg["food_output"] = 0
    for c in raw["countries"]:
        c["food_stock"] = 0
    import io
    import tempfile
    from pathlib import Path

    tmp = Path(tempfile.mkdtemp()) / "starved.yaml"
    io.open(tmp, "w", encoding="utf-8").write(yaml.safe_dump(raw, allow_unicode=True))
    report = run_balance_check(tmp, turns=5)
    assert report.famine_events, "零粮食产出应触发 famine"
    assert not report.ok
    assert any("famine" in v for v in report.violations)
    assert "RESULT: FAILED" in format_report(report)


# ============================================================ 11.7 顺序不变性
def _two_front_world(*, reverse: bool):
    a = country("a", mob=6_000, avail=6_000)
    b = country("b", mob=4_000, avail=4_000)
    c = country("c", mob=4_000, avail=4_000)
    war_ab = make_war(wid="war_ab", attackers=("a",), defenders=("b",))
    war_ac = make_war(wid="war_ac", attackers=("a",), defenders=("c",))
    regions = [
        region("a_cap", "a"), region("b_cap", "b"), region("c_cap", "c"),
        region("a_r1", "a"), region("b_r1", "b"), region("c_r1", "c"),
    ]
    front_ab = Front(
        id="f_ab", war_id="war_ab", side_a_countries=["a"], side_b_countries=["b"],
        border_regions_a=["a_r1"], border_regions_b=["b_r1"],
        deployment_by_country={"a": 2_000, "b": 800},
        supply_by_country={"a": 1.0, "b": 1.0},
        entrenchment_by_country={"a": 0.0, "b": 0.1},
        readiness_by_country={"a": 0.8, "b": 0.5},
        morale_by_country={"a": 0.7, "b": 0.5},
    )
    front_ac = Front(
        id="f_ac", war_id="war_ac", side_a_countries=["a"], side_b_countries=["c"],
        border_regions_a=["a_r1"], border_regions_b=["c_r1"],
        deployment_by_country={"a": 1_500, "c": 900},
        supply_by_country={"a": 1.0, "c": 1.0},
        entrenchment_by_country={"a": 0.0, "c": 0.2},
        readiness_by_country={"a": 0.8, "c": 0.6},
        morale_by_country={"a": 0.7, "c": 0.6},
    )
    countries = [a, b, c]
    fronts = [("f_ab", front_ab), ("f_ac", front_ac)]
    if reverse:
        countries = list(reversed(countries))
        regions = list(reversed(regions))
        fronts = list(reversed(fronts))
    world = bare_world(
        countries, regions,
        wars={"war_ab": war_ab, "war_ac": war_ac},
        fronts=dict(fronts), seed=20260728,
    )
    return world


def _battle_signature(battles):
    return [
        (bt.front_id, bt.target_region_id, bt.combat_score, bt.seeded_random,
         bt.attacker_losses, bt.defender_losses, bt.outcome.value, bt.rng_seed)
        for bt in battles
    ]


def test_shuffled_country_and_front_order_gives_identical_results():
    """11.7：打乱国家/前线的输入顺序后，同种子结果完全一致。"""
    cmds_source = {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b_r1", commitment=0.4),
        "b": _mil("b", MilitaryAction.HOLD),
        "c": _mil("c", MilitaryAction.ASSAULT, target="a_r1", commitment=0.3),
    }

    normal = _two_front_world(reverse=False)
    _, ev1, b1 = apply_combat(normal, 4, dict(cmds_source), seq_start=0)

    shuffled = _two_front_world(reverse=True)
    cmds_rev = {k: cmds_source[k] for k in reversed(list(cmds_source))}
    _, ev2, b2 = apply_combat(shuffled, 4, cmds_rev, seq_start=0)

    assert b1, "预期至少产生一场战斗"
    assert _battle_signature(b1) == _battle_signature(b2)
    # 事件序列（类型 + 描述）也应一致
    assert [(e.type, e.description) for e in ev1] == [(e.type, e.description) for e in ev2]
    # 战后前线数值一致
    for fid in ("f_ab", "f_ac"):
        assert normal.fronts[fid].deployment_by_country == shuffled.fronts[fid].deployment_by_country
        assert normal.fronts[fid].morale_by_country == pytest.approx(
            shuffled.fronts[fid].morale_by_country
        )


# ============================================================ 11.4 撤退临界
def _retreat_case(*, attacker_troops, defender_troops, commitment,
                  def_morale=0.40, action=MilitaryAction.BREAKTHROUGH, turn=2):
    a = country("a", mob=attacker_troops, avail=attacker_troops)
    b = country("b", mob=defender_troops, avail=defender_troops)
    war = make_war(attackers=("a",), defenders=("b",))
    front = Front(
        id="f1", war_id=war.id, side_a_countries=["a"], side_b_countries=["b"],
        border_regions_a=["a_r1"], border_regions_b=["b_r1"],
        deployment_by_country={"a": attacker_troops, "b": defender_troops},
        supply_by_country={"a": 1.0, "b": 1.0},
        entrenchment_by_country={"a": 0.0, "b": 0.0},
        readiness_by_country={"a": 0.9, "b": 0.5},
        morale_by_country={"a": 0.8, "b": def_morale},
    )
    regions = [region("a_cap", "a"), region("b_cap", "b"),
               region("a_r1", "a"), region("b_r1", "b")]
    world = bare_world([a, b], regions, wars={war.id: war}, fronts={"f1": front})
    before = front.deployment_by_country["b"]
    morale_before = front.morale_by_country["b"]
    world, events, battles = apply_combat(world, turn, {
        "a": _mil("a", action, target="b_r1", commitment=commitment),
        "b": _mil("b", MilitaryAction.HOLD),
    }, seq_start=0)
    after_troops = world.fronts["f1"].deployment_by_country["b"]
    after_morale = world.fronts["f1"].morale_by_country["b"]
    retreated = any(e.type == "war.retreat_extra_losses" for e in events)
    return {
        "battles": battles, "events": events, "retreated": retreated,
        "troops_before": before, "troops_after": after_troops,
        "morale_before": morale_before, "morale_after": after_morale,
    }


def test_retreat_triggers_exactly_when_documented_thresholds_are_crossed():
    """11.4：战术胜利下 撤退 ⇄ (morale_after < 0.35) 或 (troops_after < 0.40 × troops_before)。

    两个局的参数只差「防方初始士气 / 攻击动作」，一个跨过阈值、一个没有，
    用来证明阈值判定真的有鉴别力（而不是恒真或恒假）。
    """
    # 跨阈值：防方初始士气 0.30，战斗后 morale_after < 0.35
    crossed = _retreat_case(attacker_troops=1_000, defender_troops=200, commitment=0.3,
                            def_morale=0.30, action=MilitaryAction.PROBE, turn=3)
    # 未跨阈值：防方初始士气 0.60，战斗后仍 ≥ 0.35 且兵力损失有限
    intact = _retreat_case(attacker_troops=1_000, defender_troops=200, commitment=0.3,
                           def_morale=0.60, action=MilitaryAction.ASSAULT, turn=3)

    for case in (crossed, intact):
        assert case["battles"], "预期产生战斗"
        assert case["battles"][0].outcome is BattleOutcome.TACTICAL_ATTACKER_WIN, (
            f"本用例需要战术胜利局，实际 {case['battles'][0].outcome}"
        )
        expected = (
            case["morale_after"] < 0.35
            or case["troops_after"] < 0.40 * case["troops_before"]
        )
        assert case["retreated"] is expected, (
            f"retreat={case['retreated']} 但阈值条件={expected}："
            f"morale_after={case['morale_after']}, "
            f"troops {case['troops_before']}→{case['troops_after']}"
        )
        assert 0.10 <= case["morale_after"] <= 1.0

    assert crossed["retreated"] is True
    assert intact["retreated"] is False


def test_defender_front_morale_follows_formula_for_every_outcome():
    """11.4 士气公式 morale_after = clamp(morale_before − loss_rate×1.5, 0.10, 1.0)
    必须对所有战斗结局生效，而不仅仅是战术胜利。
    """
    cases = [
        # (参数, 说明) —— 覆盖决定性胜利与进攻失利两类结局
        dict(attacker_troops=2_000, defender_troops=200, commitment=0.8,
             def_morale=0.40, action=MilitaryAction.BREAKTHROUGH, turn=2),
        dict(attacker_troops=1_000, defender_troops=3_000, commitment=0.5,
             def_morale=0.90, action=MilitaryAction.ASSAULT, turn=2),
    ]
    seen_outcomes = set()
    for kwargs in cases:
        case = _retreat_case(**kwargs)
        assert case["battles"]
        battle = case["battles"][0]
        seen_outcomes.add(battle.outcome)
        loss_rate = battle.defender_losses / case["troops_before"]
        expected = min(1.0, max(0.10, case["morale_before"] - loss_rate * 1.5))
        assert case["morale_after"] == pytest.approx(expected, abs=1e-9), (
            f"{battle.outcome}: morale {case['morale_before']} → {case['morale_after']}，"
            f"按公式应为 {expected}（loss_rate={loss_rate}）"
        )
        assert case["morale_after"] < case["morale_before"], "有伤亡就必须掉士气"

    assert BattleOutcome.TACTICAL_ATTACKER_WIN not in seen_outcomes or len(seen_outcomes) > 1, (
        "本用例需要覆盖非战术胜利的结局"
    )


# ============================================================ 11.12 RAID_SUPPLY 不叠加
def _raid_event(turn, *, with_recon, front_id="f1", victim="b", raider="a"):
    return DomainEvent(
        simulation_id="sim_step8", turn=turn, sequence=0,
        phase=TurnPhase.MOBILIZATION, domain=EventDomain.WAR,
        type="military.supply_raided",
        actor_country_ids=[raider], subject_ids=[victim],
        description="破交通",
        numeric_impact={"front_id": front_id, "victim_country_id": victim,
                        "with_recon": with_recon},
        visibility=EventVisibility.public(),
    )


def _supply_world(prior_events):
    a = country("a", mob=2_000, avail=2_000)
    b = country("b", mob=2_000, avail=2_000)
    war = make_war(attackers=("a",), defenders=("b",))
    front = Front(
        id="f1", war_id=war.id, side_a_countries=["a"], side_b_countries=["b"],
        border_regions_a=["a_r1"], border_regions_b=["b_r1"],
        deployment_by_country={"a": 1_000, "b": 1_000},
        supply_by_country={},
        entrenchment_by_country={"a": 0.1, "b": 0.1},
        readiness_by_country={"a": 0.7, "b": 0.7},
        morale_by_country={"a": 0.7, "b": 0.7},
    )
    regions = [region("a_cap", "a"), region("b_cap", "b"),
               region("a_r1", "a"), region("b_r1", "b")]
    world = bare_world([a, b], regions, wars={war.id: war}, fronts={"f1": front})
    cmds = {cid: _mil(cid, MilitaryAction.HOLD) for cid in ("a", "b")}
    world, _ev, _bt = apply_combat(world, 3, cmds, prior_events=prior_events, seq_start=0)
    return world.fronts["f1"].supply_by_country


def test_raid_supply_does_not_stack_and_uses_lowest_factor():
    """11.12：同前线同受害国的多条 RAID_SUPPLY 不叠加，取最低倍率（0.75）。"""
    clean = _supply_world([])
    plain = _supply_world([_raid_event(2, with_recon=False)])
    recon = _supply_world([_raid_event(2, with_recon=True)])
    both = _supply_world([
        _raid_event(2, with_recon=False),
        _raid_event(2, with_recon=True),
        _raid_event(2, with_recon=False),
    ])

    assert plain["b"] == pytest.approx(clean["b"] * 0.85, abs=1e-9)
    assert recon["b"] == pytest.approx(clean["b"] * 0.75, abs=1e-9)
    # 三条并存也只取最低的 0.75，而不是 0.85×0.75×0.85
    assert both["b"] == pytest.approx(clean["b"] * 0.75, abs=1e-9)
    # 突袭方不受影响
    assert both["a"] == pytest.approx(clean["a"], abs=1e-9)


def test_raid_supply_expires_after_one_turn():
    clean = _supply_world([])
    stale = _supply_world([_raid_event(1, with_recon=True)])
    assert stale["b"] == pytest.approx(clean["b"], abs=1e-9)


# ============================================================ 11.14 常量由 YAML 注入
def test_changing_yaml_constants_changes_behaviour_without_code_change():
    """11.14：修改场景 YAML 常量后无需改代码即生效。"""
    import yaml

    raw = yaml.safe_load(default_scenario_path().read_text(encoding="utf-8"))
    base = load_scenario_text(yaml.safe_dump(raw, allow_unicode=True)).scenario

    tweaked_raw = copy.deepcopy(raw)
    tweaked_raw["economy_constants"]["occupied_yield"] = 0.10
    tweaked_raw["military_constants"]["raid_supply_factor"] = 0.50
    tweaked_raw["politics_constants"]["occupation_unrest_interval"] = 2
    tweaked_raw["peace_constants"]["reparations_max_ratio"] = 0.25
    tweaked = load_scenario_text(yaml.safe_dump(tweaked_raw, allow_unicode=True)).scenario

    assert base.economy_constants.occupied_yield != 0.10
    assert tweaked.economy_constants.occupied_yield == 0.10
    assert tweaked.military_constants.raid_supply_factor == 0.50
    assert tweaked.politics_constants.occupation_unrest_interval == 2
    assert tweaked.peace_constants.reparations_max_ratio == 0.25

    # 常量经 WorldState 一直传到引擎，且影响真实结算（税收与占领区产出）
    from app.engine.economy import apply_upkeep

    def first_tax(scenario):
        sim = Simulation(id="c", scenario_id=scenario.scenario_id,
                         random_seed=scenario.random_seed)
        world = WorldState.from_scenario(sim, scenario)
        # 把任意一个非首都地区改为被其他国家占领，以使 occupied_yield 生效
        victim = sorted(world.countries)[0]
        occupier = sorted(world.countries)[1]
        target = next(
            r for r in sorted(world.regions.values(), key=lambda x: x.id)
            if r.owner_country_id == victim
            and r.id != world.countries[victim].capital_region_id
        )
        target.controller_country_id = occupier
        _, events = apply_upkeep(world, 1, seq_start=0)
        return next(
            e.numeric_impact["tax_income"] for e in events
            if e.type == "economy.tax_income" and occupier in e.actor_country_ids
        )

    assert first_tax(tweaked) < first_tax(base), (
        "occupied_yield 从 0.35 降到 0.10 后，占领方税收应变小"
    )


def test_scenario_missing_constant_block_is_rejected():
    """常量缺失时必須报 ScenarioSchemaError，不得使用引擎内置默认值。"""
    import yaml

    from app.scenarios.loader import ScenarioSchemaError

    raw = yaml.safe_load(default_scenario_path().read_text(encoding="utf-8"))
    del raw["economy_constants"]["occupied_yield"]
    with pytest.raises(ScenarioSchemaError):
        load_scenario_text(yaml.safe_dump(raw, allow_unicode=True))


def test_default_scenario_file_loads_from_disk():
    result = load_scenario(default_scenario_path())
    assert result.scenario.scenario_id
    assert result.scenario.countries
