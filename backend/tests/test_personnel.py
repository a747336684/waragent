"""人事更替单测（施工步骤 7 / §11.1 / §11.2）。

候补确定性抽取、任期与失职两条更替路径、换人后的席位重置与审计痕迹。
"""
from __future__ import annotations

import os
import logging

import pytest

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
    CourtBelief,
    CourtPerson,
    CourtSeat,
    CourtSeatState,
    CourtState,
    PredictionStatus,
    ReplacementReason,
    RulingDisposition,
    SeatMemoryEntry,
    SeatPersona,
    SeatPrediction,
    TrustReadback,
)
from app.domain.enums import SimulationStatus
from app.domain.models import Persona, Simulation
from app.domain.world import WorldState
from app.engine.personnel import (
    VOID_REASON_PREFIX,
    WARN_CANDIDATE_POOL_EXHAUSTED,
    PersonnelService,
    candidate_seed,
    select_candidate,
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
        id="sim_personnel", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=0,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _constants(*, tenure: int = 10, threshold: float = 0.15) -> CourtConstants:
    return CourtConstants(
        trust=CourtTrustConstants(
            initial=0.5, minimum=0.0, maximum=1.0,
            hit_increment=0.05, miss_decrement=0.05,
            forgetting_rate=0.1, band_edges=[0.3, 0.7],
            dereliction_threshold=threshold,
        ),
        insubordination=CourtInsubordinationConstants(
            low_trust_threshold=0.4, high_obsession_threshold=0.6, probability=0.35,
        ),
        deviation=CourtDeviationConstants(
            war_commitment_step=0.10, finance_allocation_step_down=0.30,
            foreign_acceptance_penalty=0.20, interior_undermobilize_ratio=0.50,
            interior_deferred_stability_cost=0.02,
        ),
        personnel=CourtPersonnelConstants(
            tenure_turns_by_seat={s: tenure for s in COURT_SEAT_ORDER},
            candidate_selection_strategy="seeded", trust_on_replacement=0.5,
        ),
        prediction=CourtPredictionConstants(
            tolerance=0.05, observation_window_turns=3, overdue_turns=5,
        ),
        call_budget=CourtCallBudgetConstants(
            input_tokens_by_seat={s: 1200 for s in COURT_SEAT_ORDER},
            output_tokens_by_seat={s: 600 for s in COURT_SEAT_ORDER},
        ),
    )


def _person(seat: CourtSeat, pid: str) -> CourtPerson:
    b1 = CourtBelief(key=f"{seat.value}_core", value=0.5)
    b2 = CourtBelief(key=f"{seat.value}_side", value=0.5)
    return CourtPerson(
        person_id=pid, display_name=f"name_{pid}", eligible_seat=seat,
        persona=SeatPersona(
            persona_id=f"persona_{pid}", beliefs=(b1, b2),
            temperament_tags=("stern", "bold"), obsession_belief_key=b1.key,
            obsession_strength=0.4,
        ),
        monarch_persona=(
            Persona(
                risk_tolerance=0.5, diplomatic_style="balanced",
                aggression=0.5, honor_commitments=0.5,
            )
            if seat is CourtSeat.MONARCH else None
        ),
    )


def _court(*, trust: float = 0.5, tenure: int = 1, pool: int = 2) -> CourtState:
    return CourtState(
        country_id=CID,
        seats={
            s: CourtSeatState(
                incumbent=_person(s, f"in_{s.value}"), trust=trust, tenure_turns=tenure,
            )
            for s in COURT_SEAT_ORDER
        },
        candidate_pool={
            s: [_person(s, f"cand{i}_{s.value}") for i in range(pool)]
            for s in COURT_SEAT_ORDER
        },
    )


# ------------------------------------------------------- §11.2 确定性候补抽取
def test_candidate_seed_is_deterministic() -> None:
    kw = dict(random_seed=42, turn=3, country_id=CID, seat=CourtSeat.WAR_MINISTER)
    a = candidate_seed(outgoing_person_id="p1", **kw)
    assert a == candidate_seed(outgoing_person_id="p1", **kw)
    assert a != candidate_seed(outgoing_person_id="p2", **kw)
    assert a != candidate_seed(
        random_seed=42, turn=4, country_id=CID,
        seat=CourtSeat.WAR_MINISTER, outgoing_person_id="p1",
    )


def test_select_candidate_is_deterministic() -> None:
    pool = [_person(CourtSeat.WAR_MINISTER, f"c{i}") for i in range(5)]
    seed = candidate_seed(
        random_seed=7, turn=1, country_id=CID,
        seat=CourtSeat.WAR_MINISTER, outgoing_person_id="old",
    )
    first = select_candidate(pool, seed_hex=seed, strategy="seeded")
    assert first is select_candidate(pool, seed_hex=seed, strategy="seeded")
    assert first in pool


def test_empty_candidate_pool_returns_no_invented_official() -> None:
    """B5：候补池耗尽是可恢复状态，选拔器不得编造「无名官员」。"""
    assert select_candidate([], seed_hex="ab" * 32, strategy="seeded") is None


def test_empty_pool_keeps_incumbent_and_emits_structured_warning() -> None:
    svc = PersonnelService(_constants(tenure=1))
    cs = _court(tenure=9, pool=0)
    incumbent_ids = {
        seat: state.incumbent.person_id for seat, state in cs.seats.items()
    }

    records = svc.check_tenure_and_succession(
        court_state=cs, world=_world(), turn=9
    )

    assert records == []
    assert {
        seat: state.incumbent.person_id for seat, state in cs.seats.items()
    } == incumbent_ids
    assert len(svc.warnings) == len(COURT_SEAT_ORDER)
    assert {warning.code for warning in svc.warnings} == {
        WARN_CANDIDATE_POOL_EXHAUSTED
    }
    assert {warning.seat for warning in svc.warnings} == set(COURT_SEAT_ORDER)
    assert all(warning.turn == 9 for warning in svc.warnings)


def test_short_span_300_turns_exhaustion_never_crashes_or_invents_people() -> None:
    """B5 长局：有限候补耗尽后 300 回合仍五席齐全，且只出现已登记人物。"""
    svc = PersonnelService(_constants(tenure=1))
    cs = _court(tenure=0, pool=1)
    world = _world()
    allowed_ids = {
        state.incumbent.person_id for state in cs.seats.values()
    } | {
        person.person_id
        for pool in cs.candidate_pool.values()
        for person in pool
    }
    court_log = logging.getLogger("waragent.court")
    previous_disabled = court_log.disabled
    court_log.disabled = True
    try:
        for turn in range(1, 301):
            PersonnelService.advance_tenure(cs)
            svc.check_tenure_and_succession(
                court_state=cs,
                world=world,
                turn=turn,
            )
    finally:
        court_log.disabled = previous_disabled

    assert set(cs.seats) == set(COURT_SEAT_ORDER)
    assert all(state.incumbent is not None for state in cs.seats.values())
    assert {
        state.incumbent.person_id for state in cs.seats.values()
    } <= allowed_ids
    assert len(svc.warnings) == len(COURT_SEAT_ORDER) * 299
    assert {warning.code for warning in svc.warnings} == {
        WARN_CANDIDATE_POOL_EXHAUSTED
    }
    assert all(warning.incumbent_person_id in allowed_ids for warning in svc.warnings)


# ------------------------------------------------------------------- 任期推进
def test_advance_tenure_increments_every_seat() -> None:
    cs = _court(tenure=3)
    PersonnelService.advance_tenure(cs)
    assert all(st.tenure_turns == 4 for st in cs.seats.values())


# ------------------------------------------------------------ §11.1 任期到期
def test_tenure_expiry_replaces_incumbent() -> None:
    svc = PersonnelService(_constants(tenure=2))
    cs = _court(tenure=5)
    before = cs.seats[CourtSeat.WAR_MINISTER].incumbent.person_id
    records = svc.check_tenure_and_succession(
        court_state=cs, world=_world(), turn=5,
    )
    assert records, "任期已过应当更替"
    war = [r for r in records if r.seat is CourtSeat.WAR_MINISTER]
    assert war and war[0].reason is ReplacementReason.TENURE_EXPIRED
    assert war[0].outgoing_person_id == before
    assert cs.seats[CourtSeat.WAR_MINISTER].incumbent.person_id != before


# ------------------------------------------------------------ §11.1 失职下台
def test_dereliction_replaces_low_trust_seat() -> None:
    svc = PersonnelService(_constants(tenure=99, threshold=0.15))
    cs = _court(trust=0.05, tenure=1)
    records = svc.check_dereliction(court_state=cs, world=_world(), turn=4)
    assert records, "信任低于底线应当失职下台"
    assert all(r.reason is ReplacementReason.LOSS_OF_TRUST for r in records)


def test_healthy_trust_is_not_replaced() -> None:
    svc = PersonnelService(_constants(tenure=99, threshold=0.15))
    cs = _court(trust=0.8, tenure=1)
    assert svc.check_dereliction(court_state=cs, world=_world(), turn=4) == []


def test_seat_replaced_this_turn_is_not_replaced_again() -> None:
    """§10.3：同一席每回合最多更替一次。"""
    svc = PersonnelService(_constants(tenure=1, threshold=0.9))
    cs = _court(trust=0.05, tenure=9)
    world = _world()
    first = svc.check_tenure_and_succession(court_state=cs, world=world, turn=9)
    assert first
    second = svc.check_dereliction(
        court_state=cs, world=world, turn=9, already_replaced=first,
    )
    replaced_twice = {r.seat for r in first} & {r.seat for r in second}
    assert not replaced_twice


# ------------------------------------------------------------ §11.2 换人重置
def test_replacement_resets_seat_state_and_voids_predictions() -> None:
    svc = PersonnelService(_constants(tenure=1))
    cs = _court(tenure=9)
    seat_state = cs.seats[CourtSeat.WAR_MINISTER]
    seat_state.private_memories = [
        SeatMemoryEntry(turn=1, kind="READBACK", text="旧人的记忆")
    ]
    seat_state.pending_predictions = [
        SeatPrediction(
            prediction_id="pr_old", seat=CourtSeat.WAR_MINISTER,
            created_turn=1, due_turn=20, kind="WAR_ACTION_EXECUTED",
            metric="action:ASSAULT", source_memo_field="proposals[0].action",
            adopted_disposition=RulingDisposition.ADOPTED,
        )
    ]
    seat_state.last_readback = TrustReadback(
        seat=CourtSeat.WAR_MINISTER, turn=1, prediction_id="pr_old",
        status=PredictionStatus.HIT, trust_before=0.5, trust_after=0.55,
        summary="旧回读",
    )

    records = svc.check_tenure_and_succession(court_state=cs, world=_world(), turn=9)
    war = [r for r in records if r.seat is CourtSeat.WAR_MINISTER]
    assert war
    rec = war[0]

    new_state = cs.seats[CourtSeat.WAR_MINISTER]
    assert new_state.trust == 0.5, "信任应取配置初值"
    assert new_state.tenure_turns == 0, "任期归零"
    assert new_state.private_memories == [], "本席私有记忆清空"
    assert new_state.last_readback is None
    assert new_state.pending_predictions == []
    assert "pr_old" in rec.invalidated_prediction_ids, "未决预测要留审计痕迹"
    assert rec.trust_after_reset == 0.5
    assert rec.outgoing_tenure_turns >= 1


def test_void_reason_prefix_is_used_for_replacement() -> None:
    assert VOID_REASON_PREFIX == "REPLACED_"


def test_incumbent_is_never_drawn_from_pool_again() -> None:
    """§11.2：已在任者、已淘汰者不可重复抽取。"""
    svc = PersonnelService(_constants(tenure=1))
    cs = _court(tenure=9, pool=3)
    world = _world()
    seen = {cs.seats[CourtSeat.WAR_MINISTER].incumbent.person_id}
    for turn in (9, 10):
        cs.seats[CourtSeat.WAR_MINISTER].tenure_turns = 9
        svc.check_tenure_and_succession(court_state=cs, world=world, turn=turn)
        pid = cs.seats[CourtSeat.WAR_MINISTER].incumbent.person_id
        assert pid not in seen, "不得把同一个人又抽一遍"
        seen.add(pid)
