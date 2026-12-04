"""Validator 单测（施工步骤 5）：错误码、目标类型、commitment 区间、外交上限。"""
from __future__ import annotations

import os

import pytest

from app.agents.action_validator import (
    ValidationCode,
    ValidationFailure,
    hold_downgrade,
    validate,
)
from app.agents.response_parser import DiplomaticIntent, MainActionIntent, ParsedDecision, parse
from app.domain.enums import (
    DiplomaticAction,
    MilitaryAction,
    ProposalStatus,
    SimulationStatus,
    WarStatus,
)
from app.domain.models import Front, Proposal, Simulation, War, WarGoal
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)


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
    # 选一个 defender 控制的地区作为 TAKE_REGION 目标
    target_region_id = next(
        (r.id for r in world.regions.values() if r.controller_country_id == def_first),
        None,
    )
    assert target_region_id, f"{def_first} 无地区可作目标"
    goals = [
        WarGoal(
            type="TAKE_REGION",
            target_country_id=def_first,
            target_region_id=target_region_id,
        )
    ]
    war = War(
        id=wid,
        attackers=list(attackers),
        defenders=list(defenders),
        casus_belli="边境冲突",
        war_goals=goals,
        start_turn=1,
        status=WarStatus.ACTIVE,
    )
    world.wars[war.id] = war
    return war.id


def _add_front(world: WorldState, war_id: str, a: str, b: str, fid: str = "front-1") -> str:
    a_r = next(r.id for r in world.regions.values() if r.controller_country_id == a)
    b_r = next(r.id for r in world.regions.values() if r.controller_country_id == b)
    front = Front(
        id=fid,
        war_id=war_id,
        side_a_countries=[a],
        side_b_countries=[b],
        border_regions_a=[a_r],
        border_regions_b=[b_r],
    )
    world.fronts[front.id] = front
    return front.id


def _own(world: WorldState, country: str) -> set:
    return {r.id for r in world.regions.values() if r.controller_country_id == country}


def _adjacent_enemy_region(world: WorldState, mine: str, foe: str):
    controlled = _own(world, mine)
    for r in world.regions.values():
        if r.controller_country_id == foe and any(nb in controlled for nb in r.neighbors):
            return r.id
    return None


def test_hold_passes():
    world = _make_world()
    p = parse("<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>")
    cmd = validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert cmd.military[0].action is MilitaryAction.HOLD
    assert cmd.degraded is False
    assert cmd.diplomatic == []


def test_unknown_action():
    world = _make_world()
    p = parse("<DECISION>\nMAIN_ACTION: NUKE_THEM_ALL\nTARGET: NONE\n</DECISION>")
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.UNKNOWN_ACTION
    assert "HOLD" in ei.value.legal_values


def test_missing_field_when_no_main_action():
    world = _make_world()
    p = parse("<DECISION>\nSTRATEGIC_GOAL: 观望\n</DECISION>")
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.MISSING_FIELD
    assert "MAIN_ACTION" in ei.value.legal_values


def test_probe_target_not_at_war():
    world = _make_world()
    # asteria 与任何国都未交战 → 目标地区未交战
    p = parse("<DECISION>\nMAIN_ACTION: PROBE\nTARGET: bor_1\nPARAMETERS: commitment=0.2\n</DECISION>")
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    # 可能是 TARGET_NOT_FOUND （若 bor_1 不存在）或 TARGET_NOT_AT_WAR
    assert ei.value.code in (ValidationCode.TARGET_NOT_AT_WAR, ValidationCode.TARGET_NOT_FOUND)


def test_probe_target_not_adjacent():
    world = _make_world()
    _add_war(world, ["asteria"], ["draken"])
    controlled = _own(world, "asteria")
    non_adj = None
    for r in world.regions.values():
        if r.controller_country_id == "draken" and not any(nb in controlled for nb in r.neighbors):
            non_adj = r.id
            break
    if non_adj is None:
        pytest.skip("默认场景中 asteria 与 draken 所有地区均相邻，本用例不适用")
    p = parse(f"<DECISION>\nMAIN_ACTION: PROBE\nTARGET: {non_adj}\nPARAMETERS: commitment=0.15\n</DECISION>")
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.TARGET_NOT_ADJACENT


def test_commitment_out_of_range():
    world = _make_world()
    _add_war(world, ["asteria"], ["borealis"])
    tgt = _adjacent_enemy_region(world, "asteria", "borealis")
    if tgt is None:
        pytest.skip("asteria 与 borealis 无相邻地区")
    p = parse(f"<DECISION>\nMAIN_ACTION: ASSAULT\nTARGET: {tgt}\nPARAMETERS: commitment=0.95\n</DECISION>")
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.COMMITMENT_OUT_OF_RANGE
    assert ei.value.legal_values == [0.20, 0.60]


def test_fortify_not_others_region():
    world = _make_world()
    other = next(r.id for r in world.regions.values() if r.controller_country_id != "asteria")
    p = parse(f"<DECISION>\nMAIN_ACTION: FORTIFY\nTARGET: {other}\n</DECISION>")
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.TARGET_NOT_FORTIFIABLE


def test_fortify_capped_at_level_4():
    world = _make_world()
    mine = next(r for r in world.regions.values() if r.controller_country_id == "asteria")
    mine.fortification_level = 4
    p = parse(f"<DECISION>\nMAIN_ACTION: FORTIFY\nTARGET: {mine.id}\n</DECISION>")
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.TARGET_NOT_FORTIFIABLE


def test_reinforce_front_wrong_type():
    """类型混淆：拿地区 ID 当 RAID_SUPPLY 目标 → TARGET_TYPE_MISMATCH。
    §8.2 修订后 REINFORCE_FRONT/RECON 和平期可合法针对边境地区，
    不再报此错；TARGET_TYPE_MISMATCH 现由 RAID_SUPPLY/WITHDRAW 承担。"""
    world = _make_world()
    war_id = _add_war(world, ["asteria"], ["borealis"])
    _add_front(world, war_id, "asteria", "borealis")
    mine = next(r.id for r in world.regions.values() if r.controller_country_id == "asteria")
    p = parse(f"<DECISION>\nMAIN_ACTION: RAID_SUPPLY\nTARGET: {mine}\n</DECISION>")
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.TARGET_TYPE_MISMATCH


def test_reinforce_front_ok():
    world = _make_world()
    war_id = _add_war(world, ["asteria"], ["borealis"])
    front_id = _add_front(world, war_id, "asteria", "borealis")
    p = parse(f"<DECISION>\nMAIN_ACTION: REINFORCE_FRONT\nTARGET: {front_id}\n</DECISION>")
    cmd = validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert cmd.military[0].action is MilitaryAction.REINFORCE_FRONT
    assert cmd.military[0].target_id == front_id


def test_too_many_diplomatic():
    world = _make_world()
    p = ParsedDecision(main_action="HOLD", main_action_raw="HOLD")
    # v1.35：现在需要同时填充 main_actions 才能通过军事验证，
    # 不然会因 MISSING_FIELD 而拦下本测试想要验证的 TOO_MANY_DIPLOMATIC_ACTIONS。
    p.main_actions = [MainActionIntent(action="HOLD", action_raw="HOLD", target=None, commitment=None, commitment_raw=None)]
    p.diplomatic = [
        DiplomaticIntent("SEND_PUBLIC_MESSAGE", "borealis", "hi", "..."),
        DiplomaticIntent("SEND_PUBLIC_MESSAGE", "caldera", "hi", "..."),
        DiplomaticIntent("SEND_PUBLIC_MESSAGE", "durania", "hi", "..."),
    ]
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.TOO_MANY_DIPLOMATIC_ACTIONS


def test_declare_war_without_goal():
    world = _make_world()
    text = (
        "<DECISION>\n"
        "MAIN_ACTION: HOLD\n"
        "DIPLOMATIC_ACTION_1: DECLARE_WAR | borealis | 无理由\n"
        "</DECISION>"
    )
    p = parse(text)
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.WAR_GOAL_INVALID


def test_declare_war_with_take_region_goal_ok():
    world = _make_world()
    text = (
        "<DECISION>\n"
        "MAIN_ACTION: HOLD\n"
        "DIPLOMATIC_ACTION_1: DECLARE_WAR | borealis | 目标 TAKE_REGION\n"
        "</DECISION>"
    )
    p = parse(text)
    cmd = validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert len(cmd.diplomatic) == 1
    assert cmd.diplomatic[0].payload["war_goals"] == ["TAKE_REGION"]


def test_message_too_long():
    world = _make_world()
    text = "<DECISION>\nASSESSMENT: " + ("挣" * 200) + "\nMAIN_ACTION: HOLD\n</DECISION>"
    p = parse(text)
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.MESSAGE_TOO_LONG


def test_legal_actions_hint_not_whitelist():
    """§11.22 硬约束：未在 LEGAL_ACTIONS 中列出但实际合法的目标必须通过。"""
    world = _make_world()
    _add_war(world, ["asteria"], ["borealis"])
    controlled = _own(world, "asteria")
    all_adj = sorted(
        r.id for r in world.regions.values()
        if r.controller_country_id == "borealis"
        and any(nb in controlled for nb in r.neighbors)
    )
    if not all_adj:
        pytest.skip("asteria 与 borealis 无相邻地区")
    tail = all_adj[-1]
    p = parse(f"<DECISION>\nMAIN_ACTION: PROBE\nTARGET: {tail}\nPARAMETERS: commitment=0.15\n</DECISION>")
    cmd = validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert cmd.military[0].target_id == tail


def test_hold_downgrade_is_degraded():
    cmd = hold_downgrade(turn=1, country_id="asteria", source_agent_call_id="ac")
    assert cmd.military[0].action is MilitaryAction.HOLD
    assert cmd.degraded is True
    assert cmd.diplomatic == []


def test_military_command_frozen_after_validate():
    world = _make_world()
    p = parse("<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>")
    cmd = validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    with pytest.raises(Exception):
        cmd.military[0].commitment = 0.99  # MilitaryCommand frozen 斠驳

# ==================================================== 11.27 补齐：三个从未被抛出的错误码
def test_front_action_without_any_front_is_action_not_available():
    """本国没有任何前线时：RAID_SUPPLY/WITHDRAW 整体不可用 → ACTION_NOT_AVAILABLE。
    §8.2 修订后 RECON/REINFORCE_FRONT 和平期可针对本国边境地区，
    front-x 既不是前线也不是边境地区 → TARGET_NOT_FOUND。"""
    world = _make_world()
    assert not world.fronts
    for act in ("RAID_SUPPLY", "WITHDRAW"):
        p = parse("<DECISION>\nMAIN_ACTION: " + act + "\nTARGET: front-x\n</DECISION>")
        with pytest.raises(ValidationFailure) as ei:
            validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
        assert ei.value.code is ValidationCode.ACTION_NOT_AVAILABLE, act
        assert "HOLD" in ei.value.legal_values
    for act in ("RECON", "REINFORCE_FRONT"):
        p = parse("<DECISION>\nMAIN_ACTION: " + act + "\nTARGET: front-x\n</DECISION>")
        with pytest.raises(ValidationFailure) as ei:
            validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
        assert ei.value.code is ValidationCode.TARGET_NOT_FOUND, act


def test_front_action_available_again_once_a_front_exists():
    """反例：有前线时同一个动作必须能通过，证明上一个用例不是恒报错。"""
    world = _make_world()
    war_id = _add_war(world, ["asteria"], ["borealis"])
    front_id = _add_front(world, war_id, "asteria", "borealis")
    p = parse("<DECISION>\nMAIN_ACTION: RECON\nTARGET: " + front_id + "\n</DECISION>")
    cmd = validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert cmd.military[0].action is MilitaryAction.RECON


def test_fortify_without_enough_treasury_is_insufficient_resources():
    """11.9：工事费用 = fortify_cost_base x (等级+1)；国库不足 → INSUFFICIENT_RESOURCES。"""
    world = _make_world()
    mine = next(r for r in world.regions.values() if r.controller_country_id == "asteria")
    mine.fortification_level = 1
    cost = world.military_constants.fortify_cost_base * 2

    # 刚好够：必须通过
    world.countries["asteria"].treasury = int(cost)
    p = parse("<DECISION>\nMAIN_ACTION: FORTIFY\nTARGET: " + mine.id + "\n</DECISION>")
    cmd = validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert cmd.military[0].action is MilitaryAction.FORTIFY

    # 差 1 块钱：必须报错
    world.countries["asteria"].treasury = int(cost) - 1
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.INSUFFICIENT_RESOURCES
    assert str(int(cost)) in ei.value.original_intent


def _accept_decision(target: str) -> str:
    return (
        "<DECISION>\nMAIN_ACTION: HOLD\n"
        "DIPLOMATIC_ACTION_1: ACCEPT_PROPOSAL | " + target + " | 同意\n"
        "</DECISION>"
    )


def test_accept_proposal_without_pending_proposal_is_duplicate_proposal():
    """响应一个不存在/已终态的提议 → DUPLICATE_PROPOSAL（diplomacy 依赖 validator 兜底）。"""
    world = _make_world()
    p = parse(_accept_decision("borealis"))
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.DUPLICATE_PROPOSAL


def test_accept_proposal_passes_only_while_proposal_is_pending():
    """反例 + 边界：PENDING 时通过，转为 ACCEPTED 后再接受就是 DUPLICATE_PROPOSAL。"""
    world = _make_world()
    proposal = Proposal(
        id="pr-1",
        type="PROPOSE_ALLIANCE",
        sender="borealis",
        recipients=["asteria"],
        status=ProposalStatus.PENDING,
        created_turn=1,
        expires_turn=3,
    )
    world.proposals[proposal.id] = proposal
    p = parse(_accept_decision("borealis"))

    cmd = validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert cmd.diplomatic[0].action is DiplomaticAction.ACCEPT_PROPOSAL

    world.proposals[proposal.id] = proposal.model_copy(
        update={"status": ProposalStatus.ACCEPTED}
    )
    with pytest.raises(ValidationFailure) as ei:
        validate(p, world=world, country_id="asteria", turn=1, source_agent_call_id="ac")
    assert ei.value.code is ValidationCode.DUPLICATE_PROPOSAL
