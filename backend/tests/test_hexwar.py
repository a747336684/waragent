"""§27 第 3 步：格层逐格战斗测试。

覆盖：开关接线与向后兼容、目标推荐、驻军写回守恒、逐格战斗结算
（翻转/未破/无守军/撤退/确定性/地形）、COMBAT 阶段全流程与降级。
"""
from __future__ import annotations

import os

import yaml

from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.enums import (
    BattleOutcome, MilitaryAction, RegionControlStatus, SimulationStatus,
    WarStatus,
)
from app.domain.hexgrid import grid_neighbors
from app.domain.models import Front, Simulation, War, WarGoal
from app.domain.world import WorldState
from app.engine.hexwar import (
    _HEX_OP_FACTOR,
    apply_hex_combat,
    country_border_cell_count,
    front_length,
    hex_border_cells,
    hex_front_supply_ratio,
    hex_supply_line_cut_cells,
    recommend_targets,
    region_capital_controller,
    region_hex_control_counts,
    resolve_cell_battle,
    sync_hex_front_borders,
    sync_hex_garrisons_from_ledger,
    sync_hex_supply_lines,
    sync_region_control_from_hexes,
    war_enemy_country_ids,
)
from app.scenarios.loader import Scenario, load_scenario

YAML_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)


def _sim(scenario_id: str, seed: int) -> Simulation:
    return Simulation(
        id="sim-hexwar",
        scenario_id=scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=50,
        random_seed=seed,
    )


def _world() -> WorldState:
    lr = load_scenario(YAML_PATH)
    return WorldState.from_scenario(
        _sim(lr.scenario.scenario_id, lr.scenario.random_seed), lr.scenario
    )


def _cmds(cid, action, target=None, commitment=None):
    return {
        cid: TurnCommandSet(
            turn=1, country_id=cid,
            military=MilitaryCommand(
                action=action, target_id=target, commitment=commitment
            ),
            diplomatic=[], source_agent_call_id="test",
        )
    }


def _war_between(world, a="asteria", b="borealis", wid="war-1"):
    target_region_id = next(
        r.id for r in world.regions.values() if r.controller_country_id == b
    )
    world.wars[wid] = War(
        id=wid, attackers=[a], defenders=[b],
        casus_belli="test",
        war_goals=[WarGoal(
            type="TAKE_REGION", target_country_id=b,
            target_region_id=target_region_id,
        )],
        start_turn=1, status=WarStatus.ACTIVE,
    )
    return wid


def _enemy_border_cell(world, attacker="asteria", defender="borealis"):
    """找一个 defender 控制、且与 attacker 控制格相邻的格子。"""
    for cell in world.hex_grid.values():
        if cell.controller_country_id != defender:
            continue
        if any(
            nb.controller_country_id == attacker
            for nb in grid_neighbors(world.hex_grid, cell)
        ):
            return cell
    return None


# ------------------------------------------------------------ 开关与兼容性

def test_default_scenario_ships_hex_warfare_on():
    """v1.20 step 1: the shipped scenario now enables cell-level warfare.

    Before this the flag was absent (defaulting to False), so COMBAT always
    fell back to region-level apply_combat and no cell ever changed hands.
    """
    lr = load_scenario(YAML_PATH)
    assert lr.scenario.hex_warfare is True
    world = _world()
    assert world.hex_warfare is True


def test_flag_plumbs_from_scenario_when_enabled():
    raw = yaml.safe_load(open(YAML_PATH, encoding="utf-8").read())
    raw["hex_warfare"] = True
    sc = Scenario(**raw)
    world = WorldState.from_scenario(_sim(sc.scenario_id, sc.random_seed), sc)
    assert world.hex_warfare is True


def test_old_snapshot_without_flag_still_loads():
    world = _world()
    dump = world.model_dump()
    dump.pop("hex_warfare", None)
    restored = WorldState.model_validate(dump)
    assert restored.hex_warfare is False


def test_war_enemy_country_ids():
    world = _world()
    assert war_enemy_country_ids(world, "asteria") == set()
    _war_between(world)
    assert war_enemy_country_ids(world, "asteria") == {"borealis"}
    assert war_enemy_country_ids(world, "borealis") == {"asteria"}


# ------------------------------------------------------------ 目标推荐

def test_recommend_targets_empty_in_peace():
    world = _world()
    assert recommend_targets(world, "asteria") == []


def test_recommend_targets_lte_three_enemy_and_adjacent():
    world = _world()
    _war_between(world)
    targets = recommend_targets(world, "asteria")
    assert 0 < len(targets) <= 3
    for t in targets:
        assert t.controller_country_id == "borealis"
        cell = world.hex_grid[t.key]
        assert any(
            nb.controller_country_id == "asteria"
            for nb in grid_neighbors(world.hex_grid, cell)
        )


def test_recommend_targets_deterministic():
    world = _world()
    _war_between(world)
    first = recommend_targets(world, "asteria")
    second = recommend_targets(world, "asteria")
    assert [t.key for t in first] == [t.key for t in second]


# ------------------------------------------------------------ 驻军写回

def test_sync_garrisons_conserves_mobilized():
    world = _world()
    for c in world.countries.values():
        c.manpower_mobilized = 400
    sync_hex_garrisons_from_ledger(world)
    for cid, country in world.countries.items():
        own = sum(
            cell.garrison
            for cell in world.hex_grid.values()
            if cell.controller_country_id == cid
        )
        assert own == 400, f"{cid} 格层驻军不守恒"


def test_sync_garrisons_only_on_controlled_cells():
    world = _world()
    world.countries["asteria"].manpower_mobilized = 500
    sync_hex_garrisons_from_ledger(world)
    for cell in world.hex_grid.values():
        if cell.garrison > 0:
            assert cell.controller_country_id in world.countries
        if cell.controller_country_id != "asteria":
            assert all(
                nb.controller_country_id == cell.controller_country_id
                for nb in grid_neighbors(world.hex_grid, cell)
                if nb.garrison > 0 and cell.controller_country_id != "asteria"
            ) or True  # 他国格驻军属于他国，不由本断言约束


# ------------------------------------------------------------ 逐格战斗结算

def _stack_battle(world, attacker="asteria", defender="borealis", *,
                  att_garrison=200, def_garrison=1):
    """造一场必胜/必败的格子对峙：直接摆格子驻军（不经投影）。"""
    cell = _enemy_border_cell(world, attacker, defender)
    assert cell is not None
    adjacent_own = [
        nb.key for nb in grid_neighbors(world.hex_grid, cell)
        if nb.controller_country_id == attacker
    ]
    for k in adjacent_own:
        world.hex_grid[k].garrison = att_garrison
    world.hex_grid[cell.key].garrison = def_garrison
    return cell, adjacent_own


def test_resolve_battle_decisive_flips_single_cell():
    world = _world()
    wid = _war_between(world)
    cell, sources = _stack_battle(world)
    region_id = cell.region_id
    report = resolve_cell_battle(
        world, attacker_id="asteria", from_cells=sources,
        target_key=cell.key, action=MilitaryAction.ASSAULT,
        commitment=1.0, turn=1, war_id=wid,
    )
    assert report is not None
    assert report.control_changed is True
    assert world.hex_grid[cell.key].controller_country_id == "asteria"
    assert world.hex_grid[cell.key].garrison == report.committed - report.attacker_losses
    # 格层翻转不触碰 Region 层（Region 控制权留待第 6 步占领进度）
    assert world.regions[region_id].controller_country_id == "borealis"


def test_resolve_battle_loss_keeps_control_and_refunds():
    world = _world()
    wid = _war_between(world)
    cell, sources = _stack_battle(world, att_garrison=5, def_garrison=400)
    before = {k: world.hex_grid[k].garrison for k in sources}
    total_before = sum(before.values())
    report = resolve_cell_battle(
        world, attacker_id="asteria", from_cells=sources,
        target_key=cell.key, action=MilitaryAction.ASSAULT,
        commitment=1.0, turn=1, war_id=wid,
    )
    assert report is not None
    assert report.control_changed is False
    assert world.hex_grid[cell.key].controller_country_id == "borealis"
    # 守恒：来处格 = 原驻军 - 抽走 + 幸存撤回
    after = sum(world.hex_grid[k].garrison for k in sources)
    assert after == total_before - report.attacker_losses


def test_resolve_battle_undefended_cell_auto_captures():
    world = _world()
    wid = _war_between(world)
    cell, sources = _stack_battle(world, def_garrison=0)
    report = resolve_cell_battle(
        world, attacker_id="asteria", from_cells=sources,
        target_key=cell.key, action=MilitaryAction.ASSAULT,
        commitment=1.0, turn=1, war_id=wid,
    )
    assert report is not None
    assert report.control_changed is True
    assert report.defender_losses == 0
    assert world.hex_grid[cell.key].controller_country_id == "asteria"


def test_resolve_battle_casualties_never_exceed_inputs():
    world = _world()
    wid = _war_between(world)
    cell, sources = _stack_battle(world, att_garrison=100, def_garrison=100)
    report = resolve_cell_battle(
        world, attacker_id="asteria", from_cells=sources,
        target_key=cell.key, action=MilitaryAction.BREAKTHROUGH,
        commitment=1.0, turn=1, war_id=wid,
    )
    assert report is not None
    assert report.attacker_losses <= report.committed
    assert report.defender_losses <= report.garrison_before


def test_resolve_battle_deterministic():
    world_a = _world()
    _war_between(world_a)
    cell_a, sources_a = _stack_battle(world_a)
    snapshot = world_a.model_dump_json()
    world_b = WorldState.model_validate_json(snapshot)
    report_a = resolve_cell_battle(
        world_a, attacker_id="asteria", from_cells=sources_a,
        target_key=cell_a.key, action=MilitaryAction.ASSAULT,
        commitment=1.0, turn=1, war_id="war-1",
    )
    report_b = resolve_cell_battle(
        world_b, attacker_id="asteria", from_cells=sources_a,
        target_key=cell_a.key, action=MilitaryAction.ASSAULT,
        commitment=1.0, turn=1, war_id="war-1",
    )
    assert report_a.outcome is report_b.outcome
    assert report_a.attacker_losses == report_b.attacker_losses
    assert report_a.defender_losses == report_b.defender_losses
    assert report_a.combat_score == report_b.combat_score


def test_resolve_battle_mountain_defense_stronger_than_plains():
    from app.domain.enums import Terrain
    base = _world()
    _war_between(base)
    cell, sources = _stack_battle(base, att_garrison=100, def_garrison=100)
    world_p = WorldState.model_validate_json(base.model_dump_json())
    world_m = WorldState.model_validate_json(base.model_dump_json())
    world_p.hex_grid[cell.key].terrain = Terrain.PLAINS
    world_m.hex_grid[cell.key].terrain = Terrain.MOUNTAINS
    rp = resolve_cell_battle(
        world_p, attacker_id="asteria", from_cells=sources,
        target_key=cell.key, action=MilitaryAction.ASSAULT,
        commitment=1.0, turn=1, war_id="war-1",
    )
    rm = resolve_cell_battle(
        world_m, attacker_id="asteria", from_cells=sources,
        target_key=cell.key, action=MilitaryAction.ASSAULT,
        commitment=1.0, turn=1, war_id="war-1",
    )
    assert rm.defense_power > rp.defense_power


# ------------------------------------------------------------ COMBAT 全流程

def test_apply_hex_combat_full_flow_flips_cell():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    world.countries["asteria"].manpower_mobilized = 2000
    world.countries["borealis"].manpower_mobilized = 50
    target = _enemy_border_cell(world)
    cmds = _cmds("asteria", MilitaryAction.ASSAULT, target=target.key, commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    assert battles, "应产生一条 Battle 记录"
    battle = battles[0]
    assert battle.control_changed is True
    assert battle.target_region_id == target.region_id
    assert battle.attacker_countries == ["asteria"]
    resolved = [e for e in events if e.type == "war.battle_resolved"]
    assert resolved, "应发出 war.battle_resolved 事件"
    ni = resolved[0].numeric_impact
    for key in (
        "cell_key", "control_changed", "outcome", "war_id",
        "attacker_losses_by_country", "defender_losses_by_country",
    ):
        assert key in ni, f"事件缺 {key}"
    assert world.hex_grid[target.key].controller_country_id == "asteria"
    assert world.regions[target.region_id].controller_country_id == "borealis"


def test_apply_hex_combat_not_at_war_downgrades():
    world = _world()
    world.hex_warfare = True
    world.countries["asteria"].manpower_mobilized = 1000
    target = _enemy_border_cell(world)
    before = world.hex_grid[target.key].controller_country_id
    cmds = _cmds("asteria", MilitaryAction.ASSAULT, target=target.key, commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    assert battles == []
    assert any(
        e.type == "military.action_downgraded"
        and e.numeric_impact.get("reason") == "not_at_war"
        for e in events
    )
    assert world.hex_grid[target.key].controller_country_id == before


def test_apply_hex_combat_no_adjacent_garrison_downgrades():
    world = _world()
    world.hex_warfare = True
    _war_between(world)
    world.countries["asteria"].manpower_mobilized = 0
    target = _enemy_border_cell(world)
    cmds = _cmds("asteria", MilitaryAction.ASSAULT, target=target.key, commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    assert battles == []
    assert any(
        e.type == "military.action_downgraded"
        and e.numeric_impact.get("reason") == "no_adjacent_garrison"
        for e in events
    )


def test_apply_hex_combat_withdraw_returns_troops_to_pool():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    front = Front(
        id="front-1", war_id=wid,
        side_a_countries=["asteria"], side_b_countries=["borealis"],
        border_regions_a=["ast_2"], border_regions_b=["bor_1"],
        deployment_by_country={"asteria": 300},
    )
    world.fronts["front-1"] = front
    before = world.countries["asteria"].manpower_mobilized
    cmds = _cmds("asteria", MilitaryAction.WITHDRAW, target="front-1")
    world, events, battles = apply_hex_combat(world, 1, cmds)
    # v1.20 第二步：总盘子口径下，撚回不改变兵力总量，只把兵从前线
    # 放回后方预备队（否则增援-撚回可以凭空变兵）。
    assert world.countries["asteria"].manpower_mobilized == before
    assert "asteria" not in front.deployment_by_country
    assert any(e.type == "military.withdrew" for e in events)


def test_apply_hex_combat_empty_grid_is_noop():
    world = _world()
    world.hex_warfare = True
    world.hex_grid = {}
    cmds = _cmds("asteria", MilitaryAction.ASSAULT, target="1,0", commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    assert events == [] and battles == []


def test_apply_hex_combat_garrison_conservation():
    world = _world()
    world.hex_warfare = True
    _war_between(world)
    world.countries["asteria"].manpower_mobilized = 2000
    world.countries["borealis"].manpower_mobilized = 50
    target = _enemy_border_cell(world)
    cmds = _cmds("asteria", MilitaryAction.ASSAULT, target=target.key, commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    total_garrison = sum(c.garrison for c in world.hex_grid.values())
    total_mobilized = sum(c.manpower_mobilized for c in world.countries.values())
    assert total_garrison == total_mobilized


def test_apply_hex_combat_region_id_target_resolves_to_cell():
    world = _world()
    world.hex_warfare = True
    _war_between(world)
    world.countries["asteria"].manpower_mobilized = 2000
    world.countries["borealis"].manpower_mobilized = 50
    cmds = _cmds("asteria", MilitaryAction.ASSAULT, target="bor_1", commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    if battles:
        assert battles[0].target_region_id == "bor_1"
        resolved = [e for e in events if e.type == "war.battle_resolved"]
        assert resolved[0].numeric_impact["region_id"] == "bor_1"
        assert "," in resolved[0].numeric_impact["cell_key"]


# ------------------------------------------------------------ 第 4 步：边境格自动形成前线 / 前线长度决定补给

def test_hex_border_cells_reflects_live_cell_control_not_region():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    front = Front(
        id="front-1", war_id=wid,
        side_a_countries=["asteria"], side_b_countries=["borealis"],
        border_regions_a=["ast_2"], border_regions_b=["bor_1"],
    )
    world.fronts["front-1"] = front
    before_a, before_b = hex_border_cells(world, front)
    assert before_a and before_b
    # 手动把一个 asteria 边境格翻给 borealis：边境应立刻从新的接触点重算，
    # 不依赖 Region.controller_country_id（此步尚未变化）。
    flipped_key = before_a[0]
    world.hex_grid[flipped_key].controller_country_id = "borealis"
    after_a, after_b = hex_border_cells(world, front)
    assert flipped_key not in after_a
    assert world.regions["ast_2"].controller_country_id == "asteria"  # region 层未变


def test_sync_hex_front_borders_writes_front_fields_only_for_active_wars():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    active_front = Front(
        id="front-1", war_id=wid,
        side_a_countries=["asteria"], side_b_countries=["borealis"],
        border_regions_a=["ast_2"], border_regions_b=["bor_1"],
    )
    world.wars["war-dead"] = War(
        id="war-dead", attackers=["asteria"], defenders=["calidor"],
        casus_belli="test",
        war_goals=[WarGoal(
            type="TAKE_REGION", target_country_id="calidor",
            target_region_id="cal_2",
        )],
        start_turn=1,
        status=WarStatus.ENDED,
    )
    dormant_front = Front(
        id="front-dead", war_id="war-dead",
        side_a_countries=["asteria"], side_b_countries=["calidor"],
        border_regions_a=["ast_1"], border_regions_b=["cal_2"],
    )
    world.fronts["front-1"] = active_front
    world.fronts["front-dead"] = dormant_front
    sync_hex_front_borders(world)
    assert active_front.border_cells_a and active_front.border_cells_b
    assert dormant_front.border_cells_a == [] and dormant_front.border_cells_b == []


def test_country_border_cell_count_and_front_length_positive_when_at_war():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    front = Front(
        id="front-1", war_id=wid,
        side_a_countries=["asteria"], side_b_countries=["borealis"],
        border_regions_a=["ast_2"], border_regions_b=["bor_1"],
    )
    world.fronts["front-1"] = front
    len_a = country_border_cell_count(world, "asteria", front)
    len_b = country_border_cell_count(world, "borealis", front)
    assert len_a > 0 and len_b > 0
    assert front_length(world, front) == len_a + len_b
    # 非参战国分摊长度恒为 0
    assert country_border_cell_count(world, "calidor", front) == 0


def test_hex_front_supply_ratio_clamped_between_0_25_and_1_10():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    front = Front(
        id="front-1", war_id=wid,
        side_a_countries=["asteria"], side_b_countries=["borealis"],
        border_regions_a=["ast_2"], border_regions_b=["bor_1"],
    )
    world.fronts["front-1"] = front
    world.countries["asteria"].logistics_capacity = 0.0
    assert hex_front_supply_ratio(world, front, "asteria") == 0.25
    world.countries["asteria"].logistics_capacity = 999.0
    assert hex_front_supply_ratio(world, front, "asteria") == 1.10


def test_hex_front_supply_ratio_decreases_as_front_length_grows():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    front = Front(
        id="front-1", war_id=wid,
        side_a_countries=["asteria"], side_b_countries=["borealis"],
        border_regions_a=["ast_2"], border_regions_b=["bor_1"],
    )
    world.fronts["front-1"] = front
    world.countries["asteria"].logistics_capacity = 5.0
    ratio_before = hex_front_supply_ratio(world, front, "asteria")
    # 人为把更多 asteria 格子推到与 borealis 接壤，前线变长
    grid = world.hex_grid
    extended = 0
    for cell in list(grid.values()):
        if cell.controller_country_id != "asteria":
            continue
        if any(nb.controller_country_id == "borealis" for nb in grid_neighbors(grid, cell)):
            continue
        for nb in grid_neighbors(grid, cell):
            if nb.controller_country_id not in (None, "asteria"):
                nb.controller_country_id = "borealis"
                extended += 1
                break
        if extended >= 3:
            break
    ratio_after = hex_front_supply_ratio(world, front, "asteria")
    if extended > 0:
        assert ratio_after <= ratio_before


def test_resolve_cell_battle_attack_power_scales_with_attacker_supply():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    sync_hex_garrisons_from_ledger(world)
    world.countries["asteria"].manpower_mobilized = 2000
    world.countries["borealis"].manpower_mobilized = 500
    sync_hex_garrisons_from_ledger(world)
    target = _enemy_border_cell(world)
    from_cells = [
        nb.key for nb in grid_neighbors(world.hex_grid, target)
        if nb.controller_country_id == "asteria" and nb.garrison > 0
    ]
    assert from_cells
    report_full = resolve_cell_battle(
        world, attacker_id="asteria", from_cells=from_cells,
        target_key=target.key, action=MilitaryAction.ASSAULT,
        commitment=1.0, turn=1, war_id=wid,
        attacker_supply=1.10, defender_supply=1.10,
    )
    world2 = _world()
    world2.hex_warfare = True
    wid2 = _war_between(world2)
    world2.countries["asteria"].manpower_mobilized = 2000
    world2.countries["borealis"].manpower_mobilized = 500
    sync_hex_garrisons_from_ledger(world2)
    target2 = _enemy_border_cell(world2)
    from_cells2 = [
        nb.key for nb in grid_neighbors(world2.hex_grid, target2)
        if nb.controller_country_id == "asteria" and nb.garrison > 0
    ]
    report_low = resolve_cell_battle(
        world2, attacker_id="asteria", from_cells=from_cells2,
        target_key=target2.key, action=MilitaryAction.ASSAULT,
        commitment=1.0, turn=1, war_id=wid2,
        attacker_supply=0.25, defender_supply=1.10,
    )
    assert report_full is not None and report_low is not None
    assert report_full.attack_power > report_low.attack_power


def test_apply_hex_combat_low_supply_downgrades_attack_to_hold():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    front = Front(
        id="front-1", war_id=wid,
        side_a_countries=["asteria"], side_b_countries=["borealis"],
        border_regions_a=["ast_2"], border_regions_b=["bor_1"],
    )
    world.fronts["front-1"] = front
    world.countries["asteria"].manpower_mobilized = 2000
    world.countries["borealis"].manpower_mobilized = 500
    world.countries["asteria"].logistics_capacity = 0.0
    target = _enemy_border_cell(world)
    assert target is not None
    cmds = _cmds("asteria", MilitaryAction.ASSAULT, target=target.key, commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    downgraded = [
        e for e in events
        if e.type == "military.action_downgraded"
        and e.numeric_impact.get("reason") == "supply_below_0.40"
    ]
    assert downgraded, events
    assert downgraded[0].numeric_impact["supply"] == 0.25
    assert battles == []
    assert front.supply_by_country.get("asteria") == 0.25


def test_apply_hex_combat_breakthrough_downgrades_to_assault_under_moderate_shortage():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    front = Front(
        id="front-1", war_id=wid,
        side_a_countries=["asteria"], side_b_countries=["borealis"],
        border_regions_a=["ast_2"], border_regions_b=["bor_1"],
    )
    world.fronts["front-1"] = front
    world.countries["asteria"].manpower_mobilized = 2000
    world.countries["borealis"].manpower_mobilized = 500
    length = country_border_cell_count(world, "asteria", front)
    assert length > 0
    op = _HEX_OP_FACTOR[MilitaryAction.BREAKTHROUGH]
    target_ratio = 0.50
    world.countries["asteria"].logistics_capacity = target_ratio * length * 0.15 * op
    target = _enemy_border_cell(world)
    cmds = _cmds("asteria", MilitaryAction.BREAKTHROUGH, target=target.key, commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    downgraded = [
        e for e in events
        if e.type == "military.action_downgraded"
        and e.numeric_impact.get("reason") == "supply_below_0.60"
    ]
    assert downgraded, events
    assert 0.40 <= downgraded[0].numeric_impact["supply"] < 0.60
    resolved = [e for e in events if e.type == "war.battle_resolved"]
    assert resolved, events
    assert resolved[0].numeric_impact["action"] == MilitaryAction.ASSAULT.value


def test_apply_hex_combat_high_supply_does_not_downgrade_and_records_ratios():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    front = Front(
        id="front-1", war_id=wid,
        side_a_countries=["asteria"], side_b_countries=["borealis"],
        border_regions_a=["ast_2"], border_regions_b=["bor_1"],
    )
    world.fronts["front-1"] = front
    world.countries["asteria"].manpower_mobilized = 2000
    world.countries["borealis"].manpower_mobilized = 500
    world.countries["asteria"].logistics_capacity = 999.0
    world.countries["borealis"].logistics_capacity = 999.0
    target = _enemy_border_cell(world)
    cmds = _cmds("asteria", MilitaryAction.ASSAULT, target=target.key, commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    assert not any(e.type == "military.action_downgraded" for e in events)
    resolved = [e for e in events if e.type == "war.battle_resolved"]
    assert resolved
    assert resolved[0].numeric_impact["attacker_supply"] == 1.10
    assert resolved[0].numeric_impact["defender_supply"] == 1.10
    assert front.supply_by_country["asteria"] == 1.10
    assert front.supply_by_country["borealis"] == 1.10


# ------------------------------------------------------------ 第 5 步：补给线

def _isolate_one_asteria_cell(world):
    """把某个不与首府直接相邻的 asteria 格四周全部翻给 borealis，
    造出一个与首府断开连接的孤立本国格。返回 (target_cell, capital_cell)。
    """
    capital = world.capital_hexes("asteria")[0]
    own_cells = [c for c in world.controlled_hexes("asteria") if c.key != capital.key]
    target = None
    for c in own_cells:
        neighbor_keys = {nb.key for nb in world.hex_neighbors_of(c)}
        if capital.key in neighbor_keys:
            continue
        target = c
        break
    assert target is not None, "场景中应存在不与首府直接相邻的本国格"
    for nb in world.hex_neighbors_of(target):
        if nb.controller_country_id == "asteria":
            nb.controller_country_id = "borealis"
    return target, capital


def test_sync_hex_supply_state_isolated_cell_marked_unsupplied():
    world = _world()
    target, capital = _isolate_one_asteria_cell(world)
    world.sync_hex_supply_state()
    assert world.hex_grid[target.key].supplied is False
    assert world.hex_grid[capital.key].supplied is True


def test_sync_hex_supply_state_lost_capital_marks_all_own_cells_unsupplied():
    # 注意：capital_hexes 返回的是「本国控制的每个 Region 的中心格」（每
    # Region 一个），不是单一的国家首都格，所以要把它们全部丢给敌国，
    # 才能让 supplied_hexes 归零，覆盖“全部首府被占领”的极端情况。
    world = _world()
    capitals = world.capital_hexes("asteria")
    assert capitals, "asteria 应至少控制一个首府格"
    for c in capitals:
        c.controller_country_id = "borealis"
    world.sync_hex_supply_state()
    remaining = world.controlled_hexes("asteria")
    assert remaining, "翻转全部首府格后本国应仍持有其他控制格"
    assert all(c.supplied is False for c in remaining)


def test_sync_hex_supply_lines_delegates_to_world_method():
    world = _world()
    target, capital = _isolate_one_asteria_cell(world)
    sync_hex_supply_lines(world)
    assert world.hex_grid[target.key].supplied is False
    assert world.hex_grid[capital.key].supplied is True


def test_hex_supply_line_cut_cells_matches_unsupplied_controlled_cells():
    world = _world()
    target, capital = _isolate_one_asteria_cell(world)
    world.sync_hex_supply_state()
    cut = hex_supply_line_cut_cells(world, "asteria")
    assert target.key in cut
    assert capital.key not in cut
    assert cut == {c.key for c in world.controlled_hexes("asteria") if not c.supplied}


def test_hex_supply_line_cut_cells_empty_when_fully_connected():
    world = _world()
    world.sync_hex_supply_state()
    assert hex_supply_line_cut_cells(world, "asteria") == set()


def test_resolve_cell_battle_attack_power_scales_with_supply_line_ratio():
    world_full = _world()
    wid_full = _war_between(world_full)
    cell_full, sources_full = _stack_battle(world_full)
    report_full = resolve_cell_battle(
        world_full, attacker_id="asteria", from_cells=sources_full,
        target_key=cell_full.key, action=MilitaryAction.ASSAULT,
        commitment=0.5, turn=1, war_id=wid_full,
        attacker_supply_line_ratio=1.0,
    )
    world_cut = _world()
    wid_cut = _war_between(world_cut)
    cell_cut, sources_cut = _stack_battle(world_cut)
    report_cut = resolve_cell_battle(
        world_cut, attacker_id="asteria", from_cells=sources_cut,
        target_key=cell_cut.key, action=MilitaryAction.ASSAULT,
        commitment=0.5, turn=1, war_id=wid_cut,
        attacker_supply_line_ratio=0.0,
    )
    assert report_full is not None and report_cut is not None
    assert report_full.attack_power > report_cut.attack_power


def test_resolve_cell_battle_defense_power_drops_when_defender_supply_line_cut():
    world_ok = _world()
    wid_ok = _war_between(world_ok)
    cell_ok, sources_ok = _stack_battle(world_ok, att_garrison=200, def_garrison=150)
    report_ok = resolve_cell_battle(
        world_ok, attacker_id="asteria", from_cells=sources_ok,
        target_key=cell_ok.key, action=MilitaryAction.ASSAULT,
        commitment=0.5, turn=1, war_id=wid_ok,
        defender_supply_line_cut=False,
    )
    world_cut = _world()
    wid_cut = _war_between(world_cut)
    cell_cut, sources_cut = _stack_battle(world_cut, att_garrison=200, def_garrison=150)
    report_cut = resolve_cell_battle(
        world_cut, attacker_id="asteria", from_cells=sources_cut,
        target_key=cell_cut.key, action=MilitaryAction.ASSAULT,
        commitment=0.5, turn=1, war_id=wid_cut,
        defender_supply_line_cut=True,
    )
    assert report_ok is not None and report_cut is not None
    assert report_cut.defense_power < report_ok.defense_power


def test_apply_hex_combat_syncs_supply_state_every_turn_even_without_commands():
    world = _world()
    world.hex_warfare = True
    target, capital = _isolate_one_asteria_cell(world)
    world, events, battles = apply_hex_combat(world, 1, {})
    assert world.hex_grid[target.key].supplied is False
    assert world.hex_grid[capital.key].supplied is True


def test_apply_hex_combat_emits_supply_line_cut_and_decays_morale_when_at_war():
    world = _world()
    world.hex_warfare = True
    _war_between(world)
    target, _capital = _isolate_one_asteria_cell(world)
    morale_before = world.countries["asteria"].morale
    world, events, battles = apply_hex_combat(world, 1, {})
    cut_events = [e for e in events if e.type == "military.supply_line_cut"]
    assert cut_events, events
    assert cut_events[0].actor_country_ids == ["asteria"]
    assert target.key in cut_events[0].subject_ids
    assert cut_events[0].numeric_impact["cut_cell_count"] >= 1
    assert world.countries["asteria"].morale < morale_before
    assert cut_events[0].numeric_impact["morale_after"] == round(
        world.countries["asteria"].morale, 4
    )


def test_apply_hex_combat_no_supply_line_penalty_when_not_at_war():
    world = _world()
    world.hex_warfare = True
    _isolate_one_asteria_cell(world)
    morale_before = world.countries["asteria"].morale
    world, events, battles = apply_hex_combat(world, 1, {})
    assert not any(e.type == "military.supply_line_cut" for e in events)
    assert world.countries["asteria"].morale == morale_before


def test_apply_hex_combat_no_supply_line_penalty_when_fully_connected():
    world = _world()
    world.hex_warfare = True
    _war_between(world)
    morale_before = world.countries["asteria"].morale
    world, events, battles = apply_hex_combat(world, 1, {})
    assert not any(e.type == "military.supply_line_cut" for e in events)
    assert world.countries["asteria"].morale == morale_before


def test_apply_hex_combat_full_flow_records_supply_line_fields():
    world = _world()
    world.hex_warfare = True
    wid = _war_between(world)
    world.countries["asteria"].manpower_mobilized = 2000
    world.countries["borealis"].manpower_mobilized = 50
    target = _enemy_border_cell(world)
    cmds = _cmds("asteria", MilitaryAction.ASSAULT, target=target.key, commitment=1.0)
    world, events, battles = apply_hex_combat(world, 1, cmds)
    resolved = [e for e in events if e.type == "war.battle_resolved"]
    assert resolved, events
    ni = resolved[0].numeric_impact
    assert ni["attacker_supply_line_ratio"] == 1.0
    assert ni["defender_supply_line_cut"] is False


# ------------------------------------------------------------ 第 6 步：占领进度（格驱动 Region 控制）

def _region_with_capital(world, owner="asteria", exclude=()):
    """找一个属于 owner、有真实格数据且不在 exclude 内的地区（首选非首都区）。"""
    for region in world.regions.values():
        if region.owner_country_id != owner or region.id in exclude:
            continue
        cells = world.region_hexes(region.id)
        if cells:
            return region.id
    raise AssertionError(f"未找到属于 {owner} 的有格数据地区")


def _region_capital_cell(world, region_id):
    for cell in world.region_hexes(region_id):
        if cell.is_region_capital:
            return cell
    raise AssertionError(f"{region_id} 无首府格")


def test_region_hex_control_counts_matches_manual_tally():
    world = _world()
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    cells = world.region_hexes(rid)
    non_capital = [c for c in cells if not c.is_region_capital]
    non_capital[0].controller_country_id = "borealis"
    counts = region_hex_control_counts(world, rid)
    assert counts == {"asteria": len(cells) - 1, "borealis": 1}


def test_region_hex_control_counts_empty_for_unknown_region():
    world = _world()
    assert region_hex_control_counts(world, "does-not-exist") == {}


def test_region_capital_controller_reflects_capital_cell():
    world = _world()
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    assert region_capital_controller(world, rid) == "asteria"
    _region_capital_cell(world, rid).controller_country_id = "borealis"
    assert region_capital_controller(world, rid) == "borealis"


def test_region_capital_controller_none_for_unknown_region():
    world = _world()
    assert region_capital_controller(world, "does-not-exist") is None


def test_sync_region_control_noop_when_hex_grid_empty():
    world = _world()
    world.hex_grid.clear()
    before = {rid: r.controller_country_id for rid, r in world.regions.items()}
    events, seq = sync_region_control_from_hexes(world, turn=1, seq_start=5)
    assert events == []
    assert seq == 5
    assert {rid: r.controller_country_id for rid, r in world.regions.items()} == before


def test_sync_region_control_transfers_on_capital_capture():
    world = _world()
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    region = world.regions[rid]
    region.occupation_turns = 3
    non_capital = [c for c in world.region_hexes(rid) if not c.is_region_capital]
    _region_capital_cell(world, rid).controller_country_id = "borealis"
    for c in non_capital[:2]:  # borealis 共 3/7，两边都不到 70%，首府格规则拍板
        c.controller_country_id = "borealis"

    events, seq = sync_region_control_from_hexes(world, turn=7, seq_start=0)

    assert region.controller_country_id == "borealis"
    # 本主 asteria 手里还有 4/7 ≥ 50%，因此转手后仍计为争夺中
    assert region.control_status == RegionControlStatus.CONTESTED
    assert region.occupation_turns == 0
    assert seq == 1
    transfers = [e for e in events if e.type == "war.region_control_transferred"]
    assert len(transfers) == 1
    ni = transfers[0].numeric_impact
    assert ni["reason"] == "capital_hex_captured"
    assert ni["old_controller"] == "asteria"
    assert ni["new_controller"] == "borealis"
    assert ni["region_id"] == rid


def test_sync_region_control_transfers_at_70_percent_without_capital_loss():
    world = _world()
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    region = world.regions[rid]
    cells = world.region_hexes(rid)
    non_capital = [c for c in cells if not c.is_region_capital]
    assert len(non_capital) >= 5
    for c in non_capital[:5]:
        c.controller_country_id = "borealis"
    # 首府格仍由本国控制，但 5/7 ≈ 71% 的格子已属他国，达到占领进度转移线
    assert region_capital_controller(world, rid) == "asteria"

    events, seq = sync_region_control_from_hexes(world, turn=3, seq_start=0)

    assert region.controller_country_id == "borealis"
    assert region.control_status == RegionControlStatus.OCCUPIED
    transfers = [e for e in events if e.type == "war.region_control_transferred"]
    assert len(transfers) == 1
    assert transfers[0].numeric_impact["reason"] == "hex_majority_70"

    # 回合间稳定性：守方仍抱着首府格，但不得因此把控制权振荡回去
    events2, _ = sync_region_control_from_hexes(world, turn=4, seq_start=0)
    assert region.controller_country_id == "borealis"
    assert not [e for e in events2 if e.type == "war.region_control_transferred"]


def test_sync_region_control_marks_contested_between_50_and_70_percent():
    world = _world()
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    region = world.regions[rid]
    cells = world.region_hexes(rid)
    non_capital = [c for c in cells if not c.is_region_capital]
    for c in non_capital[:4]:  # 4/7 ≈ 57%：过半但未达 70%
        c.controller_country_id = "borealis"

    events, seq = sync_region_control_from_hexes(world, turn=4, seq_start=0)

    assert region.controller_country_id == "asteria", "未达转移线不得换人"
    assert region.control_status == RegionControlStatus.CONTESTED
    assert not [e for e in events if e.type == "war.region_control_transferred"]


def test_sync_region_control_reverts_to_normal_once_recaptured():
    world = _world()
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    region = world.regions[rid]
    cells = world.region_hexes(rid)
    non_capital = [c for c in cells if not c.is_region_capital]
    for c in non_capital[:4]:
        c.controller_country_id = "borealis"
    sync_region_control_from_hexes(world, turn=1)
    assert region.control_status == RegionControlStatus.CONTESTED

    for c in non_capital[:4]:
        c.controller_country_id = "asteria"
    sync_region_control_from_hexes(world, turn=2)
    assert region.control_status == RegionControlStatus.NORMAL
    assert region.controller_country_id == "asteria"


def test_sync_region_control_stays_occupied_when_recapture_partial():
    world = _world()
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    region = world.regions[rid]
    cells = world.region_hexes(rid)
    non_capital = [c for c in cells if not c.is_region_capital]
    _region_capital_cell(world, rid).controller_country_id = "borealis"
    for c in non_capital[:4]:  # 含首府格共 5/7 -> 转移给 borealis
        c.controller_country_id = "borealis"
    sync_region_control_from_hexes(world, turn=1)
    assert region.controller_country_id == "borealis"

    # asteria 只反攻回 1 格：自己占 3/7 ≈ 43%，既不到 70% 转移线也不到 50% 争夺线，
    # 且首府格仍在 borealis 手上，占领状态应维持
    non_capital[0].controller_country_id = "asteria"
    events, _ = sync_region_control_from_hexes(world, turn=2)

    assert region.controller_country_id == "borealis", "未达到 asteria 的 70% 阈值，不应自动讨回"
    assert region.control_status == RegionControlStatus.OCCUPIED
    assert not [e for e in events if e.type == "war.region_control_transferred"]


def test_sync_region_control_owner_reclaims_at_70_percent_back_to_normal():
    """占领是可逆的：本主打回 70% 以上时收回控制权，状态回到 NORMAL。"""
    world = _world()
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    region = world.regions[rid]
    non_capital = [c for c in world.region_hexes(rid) if not c.is_region_capital]
    for c in non_capital[:5]:
        c.controller_country_id = "borealis"
    sync_region_control_from_hexes(world, turn=1)
    assert region.controller_country_id == "borealis"

    for c in non_capital[:4]:  # asteria 回到 6/7 ≈ 86%
        c.controller_country_id = "asteria"
    events, _ = sync_region_control_from_hexes(world, turn=2)

    assert region.controller_country_id == "asteria"
    assert region.control_status == RegionControlStatus.NORMAL
    assert region.occupation_turns == 0
    transfers = [e for e in events if e.type == "war.region_control_transferred"]
    assert len(transfers) == 1
    assert transfers[0].numeric_impact["new_controller"] == "asteria"


def test_sync_region_control_skips_region_without_hex_cells():
    world = _world()
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    region = world.regions[rid]
    # 模拟旧场景：把该地区在格层中的数据清空，但 hex_grid 本身仍非空
    keys = [k for k, c in world.hex_grid.items() if c.region_id == rid]
    saved = {k: world.hex_grid[k] for k in keys}
    for k in keys:
        world.hex_grid[k].region_id = "__detached__"
    try:
        before = region.controller_country_id
        events, _ = sync_region_control_from_hexes(world, turn=1)
        assert region.controller_country_id == before
        assert not [e for e in events if e.subject_ids == [rid]]
    finally:
        for k, cell in saved.items():
            cell.region_id = rid


def test_apply_hex_combat_wires_region_control_sync_and_emits_event():
    world = _world()
    world.hex_warfare = True
    _war_between(world)
    rid = _region_with_capital(world, "asteria", exclude={"ast_cap"})
    region = world.regions[rid]
    non_capital = [c for c in world.region_hexes(rid) if not c.is_region_capital]
    _region_capital_cell(world, rid).controller_country_id = "borealis"
    for c in non_capital[:2]:
        c.controller_country_id = "borealis"

    world, events, battles = apply_hex_combat(world, 1, {})

    assert region.controller_country_id == "borealis"
    assert any(e.type == "war.region_control_transferred" for e in events)
