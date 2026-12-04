"""阳奉阴违单测（施工步骤 6 / §9.2 / §9.3）。"""
from __future__ import annotations

import os

from app.domain.commands import (
    DiplomaticCommand,
    MilitaryCommand,
    TurnCommandSet,
)
from app.domain.constants import (
    CourtCallBudgetConstants,
    CourtConstants,
    CourtDeviationConstants,
    CourtInsubordinationConstants,
    CourtPersonnelConstants,
    CourtPredictionConstants,
    CourtTrustConstants,
)
from app.domain.court import (
    COURT_SEAT_ORDER,
    MINISTER_SEATS,
    CourtBelief,
    CourtPerson,
    CourtRuling,
    CourtSeat,
    CourtSeatState,
    CourtState,
    DeviationKind,
    RulingDisposition,
    SeatPersona,
)
from app.domain.enums import DiplomaticAction, MilitaryAction, SimulationStatus
from app.domain.models import Persona, Simulation
from app.domain.world import WorldState
from app.engine.insubordination import (
    InsubordinationEngine,
    deviation_seed,
    roll_from_seed,
)
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)
CID = "asteria"


def _world() -> WorldState:
    lr = load_scenario(SCENARIO)
    sim = Simulation(
        id="sim_insub", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=0,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _constants(*, probability=1.0, trust_gate=0.4, obsession_gate=0.6) -> CourtConstants:
    return CourtConstants(
        trust=CourtTrustConstants(
            initial=0.5, minimum=0.0, maximum=1.0,
            hit_increment=0.05, miss_decrement=0.05,
            forgetting_rate=0.1, band_edges=[0.3, 0.7],
            dereliction_threshold=0.15,
        ),
        insubordination=CourtInsubordinationConstants(
            low_trust_threshold=trust_gate,
            high_obsession_threshold=obsession_gate,
            probability=probability,
        ),
        deviation=CourtDeviationConstants(
            war_commitment_step=0.10,
            finance_allocation_step_down=0.30,
            foreign_acceptance_penalty=0.20,
            interior_undermobilize_ratio=0.50,
            interior_deferred_stability_cost=0.02,
        ),
        personnel=CourtPersonnelConstants(
            tenure_turns_by_seat={s: 10 for s in COURT_SEAT_ORDER},
            candidate_selection_strategy="first_eligible",
            trust_on_replacement=0.5,
        ),
        prediction=CourtPredictionConstants(
            tolerance=0.05, observation_window_turns=3, overdue_turns=5,
        ),
        call_budget=CourtCallBudgetConstants(
            input_tokens_by_seat={s: 1200 for s in COURT_SEAT_ORDER},
            output_tokens_by_seat={s: 600 for s in COURT_SEAT_ORDER},
        ),
    )


def _person(seat: CourtSeat, *, obsession: float) -> CourtPerson:
    b1 = CourtBelief(key=f"{seat.value}_core", value=0.5)
    b2 = CourtBelief(key=f"{seat.value}_side", value=0.5)
    return CourtPerson(
        person_id=f"person_{seat.value}",
        display_name=f"name_{seat.value}",
        eligible_seat=seat,
        persona=SeatPersona(
            persona_id=f"persona_{seat.value}",
            beliefs=(b1, b2),
            temperament_tags=("stern", "bold"),
            obsession_belief_key=b1.key,
            obsession_strength=obsession,
        ),
        monarch_persona=(
            Persona(
                risk_tolerance=0.5, diplomatic_style="balanced",
                aggression=0.5, honor_commitments=0.5,
            )
            if seat is CourtSeat.MONARCH else None
        ),
    )


def _court(*, trust: float = 0.1, obsession: float = 0.9) -> CourtState:
    return CourtState(
        country_id=CID,
        seats={
            s: CourtSeatState(
                incumbent=_person(s, obsession=obsession),
                trust=trust, tenure_turns=1,
            )
            for s in COURT_SEAT_ORDER
        },
    )


def _ruling(disposition: RulingDisposition) -> CourtRuling:
    return CourtRuling(
        dispositions={s: disposition for s in MINISTER_SEATS},
        reason="test",
    )


def _cmd(*mils: MilitaryCommand, ruling=None) -> TurnCommandSet:
    return TurnCommandSet(
        turn=1, country_id=CID, military=list(mils),
        source_agent_call_id="ac_test", court_ruling=ruling,
    )


def _rejected_cmd() -> TurnCommandSet:
    return _cmd(
        MilitaryCommand(action=MilitaryAction.ASSAULT, commitment=0.30),
        ruling=_ruling(RulingDisposition.REJECTED),
    )


# ------------------------------------------------------------- 兼容保证
def test_no_constants_means_no_deviation():
    """§15：缺 CourtConstants 时实际命令必须等于官方命令。"""
    w = _world()
    cmd = _rejected_cmd()
    ctx = InsubordinationEngine(None).build_context(
        command=cmd, world=w, court_state=_court(),
    )
    assert ctx.deviations == ()
    assert ctx.effective_command == cmd


def test_no_court_state_means_no_deviation():
    w = _world()
    cmd = _rejected_cmd()
    ctx = InsubordinationEngine(_constants()).build_context(
        command=cmd, world=w, court_state=None,
    )
    assert ctx.deviations == ()
    assert ctx.effective_command == cmd


def test_adopted_seat_never_deviates():
    """§9.2 条件 1：未被 REJECTED 的席位不掌。"""
    w = _world()
    cmd = _cmd(
        MilitaryCommand(action=MilitaryAction.ASSAULT, commitment=0.30),
        ruling=_ruling(RulingDisposition.ADOPTED),
    )
    ctx = InsubordinationEngine(_constants()).build_context(
        command=cmd, world=w, court_state=_court(),
    )
    assert ctx.deviations == ()


def test_partially_adopted_seat_never_deviates():
    """PARTIAL 不是明确驳回，不得触发阳奉阴违。"""
    cmd = _cmd(
        MilitaryCommand(action=MilitaryAction.ASSAULT, commitment=0.30),
        ruling=_ruling(RulingDisposition.PARTIAL),
    )
    ctx = InsubordinationEngine(_constants()).build_context(
        command=cmd, world=_world(), court_state=_court(),
    )
    assert cmd.rejected_seats == ()
    assert ctx.deviations == ()


def test_high_trust_seat_never_deviates():
    """§9.2 条件 2：信任不低于阈值就不掌。"""
    w = _world()
    ctx = InsubordinationEngine(_constants()).build_context(
        command=_rejected_cmd(), world=w, court_state=_court(trust=0.95),
    )
    assert ctx.deviations == ()


def test_low_obsession_seat_never_deviates():
    """§9.2 条件 3：执念不高于阈值就不掌。"""
    w = _world()
    ctx = InsubordinationEngine(_constants()).build_context(
        command=_rejected_cmd(), world=w, court_state=_court(obsession=0.05),
    )
    assert ctx.deviations == ()


# --------------------------------------------------------------- 确定性
def test_deviation_seed_is_deterministic():
    """§2.7：同输入同种子，禁用内置 hash()。"""
    a = deviation_seed(
        random_seed=42, turn=3, country_id=CID, seat=CourtSeat.WAR_MINISTER,
    )
    b = deviation_seed(
        random_seed=42, turn=3, country_id=CID, seat=CourtSeat.WAR_MINISTER,
    )
    assert a == b and len(a) == 64


def test_seed_differs_by_seat_and_turn():
    base = dict(random_seed=42, turn=3, country_id=CID)
    war = deviation_seed(seat=CourtSeat.WAR_MINISTER, **base)
    fin = deviation_seed(seat=CourtSeat.FINANCE_MINISTER, **base)
    later = deviation_seed(
        random_seed=42, turn=4, country_id=CID, seat=CourtSeat.WAR_MINISTER,
    )
    assert war != fin and war != later


def test_roll_from_seed_is_in_unit_range():
    for turn in range(1, 12):
        roll = roll_from_seed(deviation_seed(
            random_seed=7, turn=turn, country_id=CID,
            seat=CourtSeat.WAR_MINISTER,
        ))
        assert 0.0 <= roll < 1.0


def test_replay_with_same_seed_is_byte_identical():
    """DoD：同种子重放，执行上下文逐字节一致。"""
    eng = InsubordinationEngine(_constants())
    one = eng.build_context(
        command=_rejected_cmd(), world=_world(), court_state=_court(),
    )
    two = eng.build_context(
        command=_rejected_cmd(), world=_world(), court_state=_court(),
    )
    assert one.model_dump_json() == two.model_dump_json()


# --------------------------------------------------------------- 概率门
def test_probability_one_triggers_deviation():
    ctx = InsubordinationEngine(_constants(probability=1.0)).build_context(
        command=_rejected_cmd(), world=_world(), court_state=_court(),
    )
    assert any(d.triggered for d in ctx.deviations)


def test_probability_zero_records_the_roll_but_never_triggers():
    """D-62：掷了没中要留痕，triggered=False 但 rng_roll 有值。"""
    ctx = InsubordinationEngine(_constants(probability=0.0)).build_context(
        command=_rejected_cmd(), world=_world(), court_state=_court(),
    )
    assert ctx.deviations != ()
    for dev in ctx.deviations:
        assert dev.triggered is False
        assert dev.applied is False
        assert dev.rng_seed != ""


# --------------------------------------------------------------- 四种偏移
def _kinds(ctx, *, applied_only=True):
    return {d.kind for d in ctx.deviations if d.applied or not applied_only}


def test_war_overcommit_raises_commitment_within_legal_range():
    """§9.3：军务只往上推一档，且不得推出合法区间。"""
    ctx = InsubordinationEngine(_constants()).build_context(
        command=_rejected_cmd(), world=_world(), court_state=_court(),
    )
    assert DeviationKind.WAR_OVERCOMMIT in _kinds(ctx)
    got = ctx.effective_command.military[0].commitment
    assert got is not None and 0.20 <= got <= 0.60
    assert got > 0.30


def test_war_adapter_never_touches_mobilize():
    """D-61：MOBILIZE 是内政的车道，军务不插手。"""
    cmd = _cmd(
        MilitaryCommand(action=MilitaryAction.MOBILIZE, commitment=0.30),
        ruling=_ruling(RulingDisposition.REJECTED),
    )
    ctx = InsubordinationEngine(_constants()).build_context(
        command=cmd, world=_world(), court_state=_court(),
    )
    assert DeviationKind.WAR_OVERCOMMIT not in _kinds(ctx)


def test_interior_undermobilize_lowers_ratio_and_defers_cost():
    cmd = _cmd(
        MilitaryCommand(action=MilitaryAction.MOBILIZE, commitment=0.40),
        ruling=_ruling(RulingDisposition.REJECTED),
    )
    ctx = InsubordinationEngine(_constants()).build_context(
        command=cmd, world=_world(), court_state=_court(),
    )
    assert DeviationKind.INTERIOR_UNDERMOBILIZE in _kinds(ctx)
    assert ctx.effective_command.military[0].commitment < 0.40
    assert ctx.deferred_domestic_effects != ()


def test_foreign_soften_marks_tone_and_penalty():
    cmd = TurnCommandSet(
        turn=1, country_id=CID, source_agent_call_id="ac_test",
        military=[MilitaryCommand(action=MilitaryAction.HOLD)],
        diplomatic=[DiplomaticCommand(
            action=DiplomaticAction.PROPOSE_ALLIANCE,
            target_country_id="borealis",
        )],
        court_ruling=_ruling(RulingDisposition.REJECTED),
    )
    ctx = InsubordinationEngine(_constants()).build_context(
        command=cmd, world=_world(), court_state=_court(),
    )
    assert DeviationKind.FOREIGN_SOFTEN in _kinds(ctx)
    delivery = ctx.diplomatic_delivery["borealis"]
    assert delivery.acceptance_penalty > 0.0


def test_official_command_is_never_mutated():
    """§2 不变量：命令冻结后不覆写；偏移只落在副本上。"""
    cmd = _rejected_cmd()
    InsubordinationEngine(_constants()).build_context(
        command=cmd, world=_world(), court_state=_court(),
    )
    assert cmd.military[0].commitment == 0.30
