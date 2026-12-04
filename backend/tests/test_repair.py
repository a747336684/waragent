"""Repair 单测（施工步骤 5）：一次修复 + HOLD 降级 + AgentCall 状态 + 提示黑名单。"""
from __future__ import annotations

import os

import pytest

from app.agents.action_validator import ValidationCode, ValidationFailure
from app.agents.llm_gateway import LlmResult
from app.agents.repair import (
    REPAIR_PROMPT_TEMPLATES,
    REPAIR_SYSTEM_PROMPT,
    build_repair_prompt,
    finalize_country_decision,
)
from app.domain.enums import AgentCallStatus, MilitaryAction, SimulationStatus
from app.domain.events import AgentCall
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)

GOOD = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"
BAD = "根本没块儿"


def _world() -> WorldState:
    lr = load_scenario(SCENARIO)
    sim = Simulation(
        id="s",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _ac() -> AgentCall:
    return AgentCall(
        simulation_id="s",
        turn=1,
        country_id="asteria",
        status=AgentCallStatus.GENERATING,
    )


class _FakeGateway:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list = []

    def call(self, *, role, system, user, country_id, temperature=None, max_tokens=None):
        self.calls.append(
            {"role": role, "system": system, "user": user, "country_id": country_id}
        )
        text = self.replies.pop(0)
        return LlmResult(
            text=text, prompt_tokens=10, completion_tokens=5, total_tokens=15, latency_ms=1
        )


def test_happy_path_no_repair():
    r = finalize_country_decision(
        raw_text=GOOD, world=_world(), country_id="asteria", turn=1, agent_call=_ac()
    )
    assert r.command.military[0].action is MilitaryAction.HOLD
    assert r.command.degraded is False
    assert r.agent_call.status is AgentCallStatus.COMPLETED
    assert r.agent_call.repair_used is False


def test_no_block_and_no_gateway_downgrades():
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1, agent_call=_ac()
    )
    assert r.command.degraded is True
    assert r.command.military[0].action is MilitaryAction.HOLD
    assert r.agent_call.status is AgentCallStatus.DEGRADED
    assert r.agent_call.repair_used is False
    assert r.failure_first.code is ValidationCode.NO_DECISION_BLOCK


def test_repair_success():
    gw = _FakeGateway([GOOD])
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1, agent_call=_ac(), gateway=gw
    )
    assert r.command.degraded is False
    assert r.command.military[0].action is MilitaryAction.HOLD
    assert r.agent_call.status is AgentCallStatus.COMPLETED
    assert r.agent_call.repair_used is True
    assert len(gw.calls) == 1
    assert gw.calls[0]["role"] == "repair"


def test_repair_fails_then_downgrades_and_no_second_repair():
    gw = _FakeGateway([BAD])
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1, agent_call=_ac(), gateway=gw
    )
    assert r.command.degraded is True
    assert r.agent_call.status is AgentCallStatus.DEGRADED
    assert r.agent_call.repair_used is True
    assert len(gw.calls) == 1  # 严禁二次修复
    assert r.failure_second is not None


def test_repair_transport_error_downgrades():
    class _RaisingGateway:
        def call(self, **kw):
            raise RuntimeError("兼容接口崩了")

    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1, agent_call=_ac(),
        gateway=_RaisingGateway(),
    )
    assert r.command.degraded is True
    assert r.agent_call.status is AgentCallStatus.DEGRADED


def test_repair_prompt_template_has_no_battle_formulas():
    """修复提示不得包含公式/阈值/战略建议（§11.27）。"""
    forbidden = (
        "combat_score", "seeded_random", "quality_factor", "morale_factor",
        "supply_factor", "terrain_factor", "fortification_factor", "posture_factor",
        "intelligence_factor", "surprise_bonus", "power_ratio", "技术建议",
    )
    for code in ValidationCode:
        vf = ValidationFailure(code=code, legal_values=["A", "B"], original_intent="foo")
        prompt = build_repair_prompt(vf)
        assert code.value in prompt
        for term in forbidden:
            assert term not in prompt, f"{code.value} 提示泄露 {term!r}"


def test_repair_system_prompt_forbids_strategy_change():
    assert "不要重新规划战略" in REPAIR_SYSTEM_PROMPT
    assert "OUTPUT_PROTOCOL" in REPAIR_SYSTEM_PROMPT


def test_all_codes_have_a_template():
    missing = [c for c in ValidationCode if c not in REPAIR_PROMPT_TEMPLATES]
    assert missing == []


def test_agentcall_parse_errors_recorded_and_tokens_summed():
    gw = _FakeGateway([BAD])
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1, agent_call=_ac(), gateway=gw
    )
    assert len(r.agent_call.parse_errors) >= 2  # 首轮失败 + 修复后失败
    assert r.agent_call.completion_tokens == 5
    assert r.agent_call.prompt_tokens == 10


RULED = (
    "<DECISION>\nMAIN_ACTION: HOLD\nPUBLIC_MESSAGE: 安民\n"
    "ADOPTED_FROM: WAR_MINISTER\n"
    "REJECTED: FINANCE_MINISTER ｜ FOREIGN_MINISTER ｜ INTERIOR_MINISTER\n"
    "RULING_REASON: 北线可破\n</DECISION>"
)
GARBAGE_RULING = (
    "<DECISION>\nMAIN_ACTION: HOLD\nPUBLIC_MESSAGE: 安民\n"
    "ADOPTED_FROM: %%%\nREJECTED: @@@\nRULING_REASON:\n</DECISION>"
)
ILLEGAL_WITH_RULING = (
    "<DECISION>\nMAIN_ACTION: TELEPORT\nPUBLIC_MESSAGE: 安民\n"
    "ADOPTED_FROM: WAR_MINISTER\nREJECTED: FINANCE_MINISTER\nRULING_REASON: 定策\n</DECISION>"
)


def _finalize(raw: str):
    return finalize_country_decision(
        raw_text=raw, world=_world(), country_id="asteria", turn=1, agent_call=_ac()
    )


def test_legacy_block_leaves_court_ruling_none():
    out = _finalize(GOOD)
    assert out.command.court_ruling is None
    assert out.command.adopted_seats == ()
    assert out.agent_call.parsed_payload == {}
    assert out.agent_call.status is AgentCallStatus.COMPLETED


def test_ruling_attached_after_old_validation_passes():
    out = _finalize(RULED)
    assert out.agent_call.status is AgentCallStatus.COMPLETED
    assert out.command.degraded is False
    ruling = out.command.court_ruling
    assert ruling is not None
    assert ruling.normalization_warnings == []
    assert [s.value for s in out.command.adopted_seats] == ["WAR_MINISTER"]
    assert [s.value for s in out.command.rejected_seats] == [
        "FINANCE_MINISTER",
        "FOREIGN_MINISTER",
        "INTERIOR_MINISTER",
    ]
    assert out.agent_call.parsed_payload["reason"] == "北线可破"


def test_broken_ruling_rows_do_not_break_a_legal_old_decision():
    out = _finalize(GARBAGE_RULING)
    assert out.agent_call.status is AgentCallStatus.COMPLETED
    assert out.command.degraded is False
    assert out.command.military[0].action is MilitaryAction.HOLD
    assert out.command.public_message == "安民"
    assert out.command.court_ruling is not None


def test_illegal_old_action_still_degrades_and_keeps_ruling():
    out = _finalize(ILLEGAL_WITH_RULING)
    assert out.agent_call.status is AgentCallStatus.DEGRADED
    assert out.command.degraded is True
    assert out.command.military[0].action is MilitaryAction.HOLD
    assert "HOLD_DOWNGRADED" in out.command.court_ruling.normalization_warnings


def test_repair_prompt_preserves_ruling_rows_only_when_present():
    from app.agents.repair import _ruling_preservation_clause
    from app.agents.response_parser import parse

    assert _ruling_preservation_clause(parse(GOOD)) == ""
    clause = _ruling_preservation_clause(parse(RULED))
    assert "ADOPTED_FROM" in clause
    assert "RULING_REASON" in clause
