"""Defect-FF 回归：LEGAL_ACTIONS 宣告的动作/目标必须能通过判官。

契约依据（`app/agents/state_compiler.py` 模块硬约束第 3 条，§11.6/§11.22）：

    - LEGAL_ACTIONS 不得包含因前置不满足而不可用的动作（§11.6/11.22）。

但和平期（无任何 ACTIVE 战争），`_pruned_attack_targets` 与
`action_validator._attack_targets` 都有一个短路：

    if r.controller_country_id not in enemy_countries and enemy_countries:
        continue          # 注意：enemy_countries 为空时整个过滤被跳过

于是和平期会把“所有邻接的非本国地区”当成进攻目标宣告出去，
而判官 `_validate_military` 对进攻类动作硬要求
`region.controller_country_id in enemies`，因此这批目标**无一例外**会被
`TARGET_NOT_AT_WAR` 拒掩。

后果：和平期模型被提示词邀请去打一场不存在的战争，每次上钩都是
“首轮判定失败 → 修复提示给出的合法值仍然全是非法目标 → 二次失败 → HOLD 降级”，
白白烧掉两次 LLM 调用并抬高 degraded 计数。

本文件把“宣告与判官必须一致”写成可执行契约，并同时反向保护战时功能不被削弱。

【§26.1 修订】上述短路已被修复，但修复方向与旧版相反：不是“和平期不宣告进攻”，
而是“和平期仍宣告进攻，但判官允许同回合 DECLARE_WAR + 进攻的突袭路径”。
因为旧写法虽然消除了不一致，却使得先手方必须“先宣战、白等一回合挖好坑”，
导致 56 次真实决策中 DECLARE_WAR 零选择。现契约：宣告的进攻目标必须在
“携带对应 DECLARE_WAR”时通过判官，而裸进攻仍必须被 TARGET_NOT_AT_WAR 拒绝。
"""
from __future__ import annotations

import os

from app.agents.action_validator import (
    ValidationCode,
    ValidationFailure,
    validate,
)
from app.agents.memories import MemoryStore
from app.agents.response_parser import parse
from app.agents.state_compiler import build_legal_actions
from app.domain.enums import MilitaryAction, SimulationStatus, WarStatus
from app.domain.models import Simulation, War, WarGoal
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)

ATTACK_NAMES = {
    MilitaryAction.PROBE.value,
    MilitaryAction.ASSAULT.value,
    MilitaryAction.BREAKTHROUGH.value,
}

# 每个进攻动作取一个落在其 commitment 合法区间内的值（避开无关的区间错误）。
_SAFE_COMMITMENT = {
    MilitaryAction.PROBE.value: 0.15,
    MilitaryAction.ASSAULT.value: 0.30,
    MilitaryAction.BREAKTHROUGH.value: 0.60,
}


def _make_world() -> WorldState:
    lr = load_scenario(SCENARIO)
    sim = Simulation(
        id="s",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=50,
        random_seed=lr.scenario.random_seed,
    )
    world = WorldState.from_scenario(sim, lr.scenario)
    # v1.20 step 1: the shipped scenario now sets hex_warfare: true.
    # The cases in this module pin the legacy region-level contract, so keep
    # them on the region path explicitly instead of inheriting the default.
    world.hex_warfare = False
    return world


def _add_war(world: WorldState, attackers, defenders, wid: str = "war-1") -> str:
    def_first = defenders[0]
    target_region_id = next(
        (r.id for r in world.regions.values() if r.controller_country_id == def_first),
        None,
    )
    assert target_region_id, "%s 无地区可作目标" % def_first
    war = War(
        id=wid,
        attackers=list(attackers),
        defenders=list(defenders),
        casus_belli="边境冲突",
        war_goals=[
            WarGoal(
                type="TAKE_REGION",
                target_country_id=def_first,
                target_region_id=target_region_id,
            )
        ],
        start_turn=1,
        status=WarStatus.ACTIVE,
    )
    world.wars[war.id] = war
    return war.id


def _attack_entries(country_id: str, world: WorldState):
    la = build_legal_actions(country_id, world)
    return [(a, t) for a, t in la.main_military if a in ATTACK_NAMES]


def _judge(
    action: str,
    target: str,
    *,
    world: WorldState,
    country_id: str,
    declare_war_on: str | None = None,
):
    """把一条宣告出来的动作交给判官，返回 None（通过）或 ValidationCode。"""
    dip = (
        "DIPLOMATIC_ACTION_1: DECLARE_WAR | %s | 边境安全，TAKE_REGION\n" % declare_war_on
        if declare_war_on
        else ""
    )
    txt = (
        "<DECISION>\nMAIN_ACTION: %s\nTARGET: %s\nPARAMETERS: commitment=%s\n%s</DECISION>"
        % (action, target, _SAFE_COMMITMENT[action], dip)
    )
    try:
        validate(
            parse(txt), world=world, country_id=country_id, turn=1,
            source_agent_call_id="ac",
        )
        return None
    except ValidationFailure as e:
        return e.code


# ------------------------------------------------------------ 核心契约
def test_every_advertised_attack_target_passes_the_validator_at_peace():
    """Defect-FF 核心：宣告为合法的进攻组合不得被判官拒掩。"""
    world = _make_world()
    assert not any(w.status is WarStatus.ACTIVE for w in world.wars.values()), \
        "前置：默认剧本第 1 回应无进行中的战争"
    country_id = sorted(world.countries.keys())[0]

    bad = []
    for action, targets in _attack_entries(country_id, world):
        for t in targets:
            holder = world.regions[t].controller_country_id
            code = _judge(
                action, t, world=world, country_id=country_id, declare_war_on=holder
            )
            if code is not None:
                bad.append((action, t, code.value))
    assert bad == [], (
        "Defect-FF：LEGAL_ACTIONS 宣告了判官必然拒绝的进攻组合 %r" % (bad,)
    )


def test_peace_time_attack_actions_are_offered_for_surprise_war():
    """§26.1：和平期必须提供进攻选项，否则模型根本无从开战。

    本断言与旧版相反：旧版要求和平期完全不列进攻动作，而那正是
    “14 回合 56 次决策、DECLARE_WAR 零选择”的首要机制成因。
    """
    world = _make_world()
    country_id = sorted(world.countries.keys())[0]
    assert world.active_war_enemies(country_id) == set()
    entries = _attack_entries(country_id, world)
    assert entries, "和平期应提供‘宣战即开打’的进攻选项"
    assert {a for a, _ in entries} == ATTACK_NAMES
    for _action, targets in entries:
        assert 0 < len(targets) <= 3, "§11.22：进攻目标最多裁剪到 3 个"


def test_peace_time_attack_without_declaring_war_is_still_rejected():
    """反向保护：没有宣战的裸进攻仍必须被 TARGET_NOT_AT_WAR 拒绝。"""
    world = _make_world()
    country_id = sorted(world.countries.keys())[0]
    action, targets = _attack_entries(country_id, world)[0]
    code = _judge(action, targets[0], world=world, country_id=country_id)
    assert code is ValidationCode.TARGET_NOT_AT_WAR, code


def test_repair_legal_values_never_list_non_enemy_regions():
    """修复提示的合法值不得包含非敌对国家控制的地区。"""
    world = _make_world()
    country_id = sorted(world.countries.keys())[0]
    # 不给 TARGET → 走 TARGET_NOT_FOUND 分支，其 legal_values 正是 _attack_targets
    p = parse("<DECISION>\nMAIN_ACTION: PROBE\nPARAMETERS: commitment=0.15\n</DECISION>")
    try:
        validate(p, world=world, country_id=country_id, turn=1, source_agent_call_id="ac")
        raise AssertionError("和平期无目标的 PROBE 应当被拒")
    except ValidationFailure as e:
        enemies = world.active_war_enemies(country_id)
        for rid in e.legal_values:
            region = world.regions.get(rid)
            assert region is not None, rid
            assert region.controller_country_id in enemies, (
                "Defect-FF：修复提示把非交战国地区 %s（控制方 %s）列为合法值"
                % (rid, region.controller_country_id)
            )


# --------------------------------------------- 反向保护：战时功能不得被削弱
def test_wartime_attack_actions_are_still_advertised():
    """一旦开战，进攻类动作必须仍然宣告出来（不得删除现有功能）。"""
    world = _make_world()
    country_id = sorted(world.countries.keys())[0]
    others = [c for c in sorted(world.countries.keys()) if c != country_id]
    # 选一个与本国控制区真正相邻的对手，否则开战也无可攻目标
    controlled = {
        r.id for r in world.regions.values()
        if r.controller_country_id == country_id
    }
    foe = None
    for cand in others:
        for r in world.regions.values():
            if r.controller_country_id == cand and any(nb in controlled for nb in r.neighbors):
                foe = cand
                break
        if foe:
            break
    assert foe, "默认剧本应存在与 %s 相邻的国家" % country_id

    _add_war(world, [country_id], [foe])
    entries = _attack_entries(country_id, world)
    assert entries, "战时仍应宣告进攻类动作"
    names = {a for a, _ in entries}
    assert names == ATTACK_NAMES, names
    for _action, targets in entries:
        assert targets, "战时进攻动作应附带至少一个目标"
        assert len(targets) <= 3, "§11.22：进攻目标最多裁剪到 3 个"


def test_wartime_advertised_targets_also_pass_the_validator():
    """同一契约在战时也必须成立（防止修复时把过滤写反）。"""
    world = _make_world()
    country_id = sorted(world.countries.keys())[0]
    controlled = {
        r.id for r in world.regions.values()
        if r.controller_country_id == country_id
    }
    foe = None
    for cand in [c for c in sorted(world.countries.keys()) if c != country_id]:
        for r in world.regions.values():
            if r.controller_country_id == cand and any(nb in controlled for nb in r.neighbors):
                foe = cand
                break
        if foe:
            break
    _add_war(world, [country_id], [foe])

    enemies = world.active_war_enemies(country_id)
    bad = []
    for action, targets in _attack_entries(country_id, world):
        for t in targets:
            holder = world.regions[t].controller_country_id
            # 已交战目标无需宣战；同时宣告的中立邻国目标需携带宣战（§26.1）。
            code = _judge(
                action, t, world=world, country_id=country_id,
                declare_war_on=None if holder in enemies else holder,
            )
            if code is not None:
                bad.append((action, t, code.value))
    assert bad == [], "战时宣告的进攻组合被判官拒掩：%r" % (bad,)


def test_hold_and_mobilize_always_available_in_both_states():
    """无论和战，HOLD/MOBILIZE 始终可用（保证模型永远有合法出路）。"""
    for with_war in (False, True):
        world = _make_world()
        country_id = sorted(world.countries.keys())[0]
        if with_war:
            foe = [c for c in sorted(world.countries.keys()) if c != country_id][0]
            _add_war(world, [country_id], [foe])
        names = {a for a, _ in build_legal_actions(country_id, world).main_military}
        assert MilitaryAction.HOLD.value in names
        assert MilitaryAction.MOBILIZE.value in names


def test_unaffordable_fortify_is_not_advertised_but_returns_when_affordable():
    """真实压力局回归：合法动作清单不能诱导模型选择判官必拒的工事。"""
    world = _make_world()
    country_id = sorted(world.countries)[0]
    base = world.military_constants.fortify_cost_base
    mine = [
        r for r in world.regions.values()
        if r.controller_country_id == country_id and r.fortification_level < 4
    ]
    assert mine
    cheapest = min(base * (r.fortification_level + 1) for r in mine)

    world.countries[country_id].treasury = max(0, int(cheapest) - 1)
    names = {a for a, _ in build_legal_actions(country_id, world).main_military}
    assert MilitaryAction.FORTIFY.value not in names

    world.countries[country_id].treasury = int(cheapest)
    entries = dict(build_legal_actions(country_id, world).main_military)
    assert MilitaryAction.FORTIFY.value in entries
    assert entries[MilitaryAction.FORTIFY.value]
