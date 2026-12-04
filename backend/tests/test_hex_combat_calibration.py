"""§34.5 / 修复项 2：格层战斗判定的分布回归测试。

§34.1 的实测数据是：57 次进攻里 39 次 DISASTER、10 次 DECISIVE、8 次 FAILED，
TACTICAL 与 STALEMATE **各 0 次**。也就是说 combat_score 只在两端取值，
中间档位形同虚设——「打了一场势均力敌的仗」这件事在引擎里根本不会发生。

v1.21/v1.22 调过 _HEX_OP_FACTOR 与 _HEX_TERRAIN_DEFENSE，v1.23 又补上了
工事与姿态两项，但此前**没有任何测试**守住分布本身。于是每次有人动系数，
两极化都可能悄悄回来。这个文件就是那道闸：在一组固定种子、力量对比
扫过 0.5~2.0 的战斗里，断言中间档必须真实出现、灾难档不得失控。

注意：这里断言的是**分布**而不是单场结果。单场结果的确定性由
test_hexwar.py 的同入同出用例负责。
"""
from __future__ import annotations

import os

from app.domain.enums import (
    BattleOutcome, MilitaryAction, SimulationStatus, WarStatus,
)
from app.domain.hexgrid import grid_neighbors
from app.domain.models import Simulation, War, WarGoal
from app.domain.world import WorldState
from app.engine.hexwar import (
    _HEX_DEFAULT_COMMITMENT, _attack_source_cells, resolve_cell_battle,
)
from app.scenarios.loader import load_scenario

YAML_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)

ATTACKER = "asteria"
DEFENDER = "borealis"


def _base_world() -> WorldState:
    lr = load_scenario(YAML_PATH)
    sim = Simulation(
        id="sim-calibration",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _arm_war(world: WorldState) -> str:
    target_region_id = next(
        r.id for r in world.regions.values()
        if r.controller_country_id == DEFENDER
    )
    world.wars["war-cal"] = War(
        id="war-cal", attackers=[ATTACKER], defenders=[DEFENDER],
        casus_belli="calibration",
        war_goals=[WarGoal(
            type="TAKE_REGION", target_country_id=DEFENDER,
            target_region_id=target_region_id,
        )],
        start_turn=1, status=WarStatus.ACTIVE,
    )
    return "war-cal"


def _enemy_border_cells(world: WorldState) -> list:
    out = []
    for key in sorted(world.hex_grid.keys()):
        cell = world.hex_grid[key]
        if cell.controller_country_id != DEFENDER:
            continue
        if any(
            nb.controller_country_id == ATTACKER
            for nb in grid_neighbors(world.hex_grid, cell)
        ):
            out.append(key)
    return out


def _run_sweep() -> list:
    """扫一遍力量对比，返回每场战斗的 (outcome, power_ratio)。

    变化维度（全部确定性，无随机）：目标格、攻守兵力比、工事等级、
    守方姿态、进攻烈度。这些正是真实对局里会同时波动的量。
    """
    base = _base_world()
    targets = _enemy_border_cells(base)
    assert targets, "默认场景里应当存在敌我相邻的边境格"

    troop_ratios = [0.6, 0.8, 1.0, 1.25, 1.6, 2.0]
    fort_levels = [0, 1, 2]
    postures = [MilitaryAction.HOLD, MilitaryAction.PROBE, None]
    actions = [
        MilitaryAction.PROBE,
        MilitaryAction.ASSAULT,
        MilitaryAction.BREAKTHROUGH,
    ]

    results = []
    for target_key in targets:
        for ratio in troop_ratios:
            for fort in fort_levels:
                for posture in postures:
                    for action in actions:
                        world = base.deep_copy()
                        war_id = _arm_war(world)
                        cell = world.hex_grid[target_key]
                        # 守方 1000 兵；攻方按比例铺在所有己方格上，
                        # 使投送出去的兵力落在守军的 0.6~2.0 倍附近。
                        cell.garrison = 1000
                        source_keys = []
                        for k, c in world.hex_grid.items():
                            if c.controller_country_id == ATTACKER:
                                c.garrison = int(1000 * ratio)
                                source_keys.append(k)
                        world.regions[cell.region_id].fortification_level = fort
                        # 必须走引擎真实的取兵路径：apply_hex_combat 用的是
                        # _attack_source_cells（深度 2，预备队沿自己地盘开上来），
                        # 而不是只取相邻格。只取相邻格会把投送量低估约四倍，
                        # 测出来的分布就不是实际对局里的分布。
                        from_cells = _attack_source_cells(
                            world.hex_grid, cell, ATTACKER
                        )
                        if not from_cells:
                            continue
                        report = resolve_cell_battle(
                            world,
                            attacker_id=ATTACKER,
                            from_cells=from_cells,
                            target_key=target_key,
                            action=action,
                            commitment=_HEX_DEFAULT_COMMITMENT[action],
                            turn=1,
                            war_id=war_id,
                            defender_action=posture,
                        )
                        if report is None:
                            continue
                        results.append((report.outcome, report.power_ratio))
    return results


def test_middle_outcomes_actually_occur():
    """TACTICAL 与 STALEMATE 必须真实出现，且合计不是零星噪声。

    §34.1 实测两者合计为 0/57。这里要求在力量对比扫过 0.6~2.0 的样本里，
    中间两档合计至少占 30%。v1.23 实测为 52.9%，留足余量；
    一旦跌破 30% 就说明判定又退化成了「非胜即溃」。
    """
    results = _run_sweep()
    assert len(results) >= 100, f"样本量不足以谈分布：{len(results)}"

    outcomes = [o for o, _ in results]
    tactical = outcomes.count(BattleOutcome.TACTICAL_ATTACKER_WIN)
    stalemate = outcomes.count(BattleOutcome.STALEMATE)
    middle_share = (tactical + stalemate) / len(outcomes)

    assert tactical > 0, "TACTICAL_ATTACKER_WIN 一次都没出现（§34.1 的老毛病）"
    assert stalemate > 0, "STALEMATE 一次都没出现（§34.1 的老毛病）"
    assert middle_share >= 0.30, (
        f"中间档占比过低：TACTICAL={tactical} STALEMATE={stalemate} "
        f"share={middle_share:.3f} < 0.30"
    )


def test_disaster_is_not_the_default_outcome():
    """DISASTER 不得再占据多数。§34.1 实测是 39/57 ≈ 68%。"""
    results = _run_sweep()
    outcomes = [o for o, _ in results]
    disaster = outcomes.count(BattleOutcome.ATTACK_DISASTER)
    share = disaster / len(outcomes)
    assert share <= 0.30, f"DISASTER 占比 {share:.3f} 仍然过高（上限 0.30，v1.23 实测 0.136）"


def test_power_ratio_lands_in_a_contestable_band():
    """power_ratio 的常态区间应当落在 0.6~1.7（修复项 2 的标定目标）。

    power_ratio 一旦常态性地跑到 3.0 以上或 0.2 以下，
    ln(power_ratio) 就会把 ±0.18 的随机项彻底淹没，中间档必然消失。
    """
    results = _run_sweep()
    ratios = [r for _, r in results]
    in_band = [r for r in ratios if 0.6 <= r <= 1.7]
    share = len(in_band) / len(ratios)
    assert share >= 0.55, (
        f"只有 {share:.3f} 的 power_ratio 落在 0.6~1.7 区间，"
        f"min={min(ratios):.3f} max={max(ratios):.3f}"
    )
