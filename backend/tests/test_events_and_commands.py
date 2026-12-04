"""施工文档 3.1.6 / 3.1.7 领域事件与命令契约。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.domain.commands import DiplomaticCommand, MilitaryCommand, TurnCommandSet
from app.domain.enums import (
    AgentCallStatus,
    DiplomaticAction,
    EventDomain,
    MilitaryAction,
    TurnPhase,
)
from app.domain.events import AgentCall, DomainEvent, EventVisibility, Snapshot


# ---------------------------------------------------------------- EventVisibility
def test_visibility_god_ok():
    v = EventVisibility.god()
    assert v.mode == "god"
    assert v.country_ids == ()
    assert v.is_visible_to(None) is True
    assert v.is_visible_to("asteria") is False


def test_visibility_public_visible_to_everyone():
    v = EventVisibility.public()
    assert v.is_visible_to("asteria") is True
    assert v.is_visible_to(None) is True


def test_visibility_restricted_requires_country_ids():
    with pytest.raises(ValidationError):
        EventVisibility(mode="restricted", country_ids=())


def test_visibility_god_forbids_country_ids():
    with pytest.raises(ValidationError):
        EventVisibility(mode="god", country_ids=("asteria",))


def test_visibility_restricted_scope():
    v = EventVisibility.restricted(["asteria", "borea"])
    assert v.is_visible_to("asteria") is True
    assert v.is_visible_to("vireth") is False
    assert v.is_visible_to(None) is True  # GOD_VIEW always sees


# ---------------------------------------------------------------- DomainEvent
def _mk_event(**overrides):
    base = dict(
        simulation_id="sim",
        turn=1,
        sequence=0,
        phase=TurnPhase.UPKEEP,
        domain=EventDomain.ECONOMY,
        type="economy.tax_income",
        description="x",
        visibility=EventVisibility.public(),
    )
    base.update(overrides)
    return DomainEvent(**base)


def test_domain_event_defaults_and_sequence():
    e = _mk_event()
    assert e.turn == 1 and e.sequence == 0
    assert e.actor_country_ids == [] and e.subject_ids == []
    assert e.numeric_impact == {}


def test_domain_event_rejects_extra_fields():
    with pytest.raises(ValidationError):
        _mk_event(extra_field="nope")


def test_domain_event_negative_turn_rejected():
    with pytest.raises(ValidationError):
        _mk_event(turn=-1)


def test_domain_event_type_length_bounds():
    with pytest.raises(ValidationError):
        _mk_event(type="")


# ---------------------------------------------------------------- AgentCall
def test_agent_call_stub_template():
    c = AgentCall.stub_template(simulation_id="sim", turn=2, country_id="asteria")
    assert c.status is AgentCallStatus.COMPLETED
    assert c.simulation_id == "sim"
    assert c.turn == 2
    assert c.country_id == "asteria"
    assert c.raw_response.startswith("[template HOLD")


# ---------------------------------------------------------------- Snapshot
def test_snapshot_requires_payload():
    with pytest.raises(ValidationError):
        Snapshot(simulation_id="sim", turn=0, payload_json="")


# ---------------------------------------------------------------- TurnCommandSet
def _mk_cmd(**overrides):
    base = dict(
        turn=1,
        country_id="asteria",
        assessment="[template HOLD]",
        strategic_goal="维持阵地",
        military=MilitaryCommand(action=MilitaryAction.HOLD),
        diplomatic=[],
        public_message=None,
        degraded=False,
        source_agent_call_id="stub_hold",
    )
    base.update(overrides)
    return TurnCommandSet(**base)


def test_hold_stub_factory_ok():
    c = TurnCommandSet.hold_stub(turn=1, country_id="asteria")
    assert c.military[0].action is MilitaryAction.HOLD
    assert c.diplomatic == []
    assert c.degraded is False


def test_at_most_two_diplomatic_commands():
    dc = DiplomaticCommand(action=DiplomaticAction.NONE)
    with pytest.raises(ValidationError):
        _mk_cmd(diplomatic=[dc, dc, dc])


def test_assessment_max_120_chars():
    with pytest.raises(ValidationError):
        _mk_cmd(assessment="x" * 121)


def test_commitment_out_of_range_rejected():
    with pytest.raises(ValidationError):
        MilitaryCommand(action=MilitaryAction.PROBE, commitment=1.5)


def test_command_rejects_extra_fields():
    with pytest.raises(ValidationError):
        _mk_cmd(hacker_field="bad")
