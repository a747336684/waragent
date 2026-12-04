"""信任策略单测（施工步骤 7 / §10.2）。

本模块是 ``CourtSeatState.trust`` / ``pending_predictions`` / ``last_readback``
的**唯一写入方**；回读不得展示内部概率阈值或执念真值。
"""
from __future__ import annotations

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
    RulingDisposition,
    SeatPersona,
    SeatPrediction,
)
from app.domain.models import Persona
from app.engine.prediction_evaluator import PredictionVerdict
from app.engine.trust_policy import (
    READBACK_SUMMARY_MAX_CHARS,
    TrustPolicy,
    register_predictions,
    void_pending_predictions,
)

CID = "asteria"


def _constants(*, forgetting: float = 0.0) -> CourtConstants:
    return CourtConstants(
        trust=CourtTrustConstants(
            initial=0.5, minimum=0.0, maximum=1.0,
            hit_increment=0.05, miss_decrement=0.05,
            forgetting_rate=forgetting, band_edges=[0.3, 0.7],
            dereliction_threshold=0.15,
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
            tenure_turns_by_seat={s: 10 for s in COURT_SEAT_ORDER},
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


def _person(seat: CourtSeat) -> CourtPerson:
    b1 = CourtBelief(key=f"{seat.value}_core", value=0.5)
    b2 = CourtBelief(key=f"{seat.value}_side", value=0.5)
    return CourtPerson(
        person_id=f"person_{seat.value}",
        display_name=f"name_{seat.value}",
        eligible_seat=seat,
        persona=SeatPersona(
            persona_id=f"persona_{seat.value}", beliefs=(b1, b2),
            temperament_tags=("stern", "bold"), obsession_belief_key=b1.key,
            obsession_strength=0.9,
        ),
        monarch_persona=(
            Persona(
                risk_tolerance=0.5, diplomatic_style="balanced",
                aggression=0.5, honor_commitments=0.5,
            )
            if seat is CourtSeat.MONARCH else None
        ),
    )


def _court(*, trust: float = 0.5) -> CourtState:
    return CourtState(
        country_id=CID,
        seats={
            s: CourtSeatState(incumbent=_person(s), trust=trust, tenure_turns=1)
            for s in COURT_SEAT_ORDER
        },
    )


def _pred(pid: str, seat: CourtSeat, *, due: int = 1) -> SeatPrediction:
    return SeatPrediction(
        prediction_id=pid, seat=seat, created_turn=1, due_turn=due,
        kind="WAR_ACTION_EXECUTED", metric="action:ASSAULT",
        source_memo_field="proposals[0].action",
        adopted_disposition=RulingDisposition.ADOPTED,
    )


def _verdict(pid: str, seat: CourtSeat, status: PredictionStatus) -> PredictionVerdict:
    return PredictionVerdict(
        prediction_id=pid, seat=seat, status=status,
        evidence_event_ids=(), reason_code="IN_BAND", evaluated_turn=2,
    )


# ------------------------------------------------- §10.1 待决预测不得被覆盖
def test_register_predictions_is_append_only() -> None:
    cs = _court()
    n1 = register_predictions(cs, [_pred("pr_1", CourtSeat.WAR_MINISTER)])
    n2 = register_predictions(cs, [_pred("pr_2", CourtSeat.WAR_MINISTER)])
    pending = cs.seats[CourtSeat.WAR_MINISTER].pending_predictions
    assert n1 == 1 and n2 == 1
    assert [p.prediction_id for p in pending] == ["pr_1", "pr_2"], (
        "待决预测不得每回合覆盖成「最后一句意见」"
    )


def test_registering_same_id_twice_does_not_duplicate() -> None:
    cs = _court()
    register_predictions(cs, [_pred("pr_1", CourtSeat.WAR_MINISTER)])
    register_predictions(cs, [_pred("pr_1", CourtSeat.WAR_MINISTER)])
    ids = [p.prediction_id for p in cs.seats[CourtSeat.WAR_MINISTER].pending_predictions]
    assert ids.count("pr_1") == 1


# ------------------------------------------------------------ §10.2 升降与夹限
def test_hit_raises_trust_and_miss_lowers_it() -> None:
    policy = TrustPolicy(_constants())

    cs_hit = _court(trust=0.5)
    register_predictions(cs_hit, [_pred("pr_1", CourtSeat.WAR_MINISTER)])
    hit = policy.apply(
        court_state=cs_hit,
        verdicts=[_verdict("pr_1", CourtSeat.WAR_MINISTER, PredictionStatus.HIT)],
        turn=2, country_id=CID,
    )
    ch = hit.change_for(CourtSeat.WAR_MINISTER)
    assert ch is not None and ch.hits == 1
    assert ch.trust_after > ch.trust_before

    cs_miss = _court(trust=0.5)
    register_predictions(cs_miss, [_pred("pr_1", CourtSeat.WAR_MINISTER)])
    miss = policy.apply(
        court_state=cs_miss,
        verdicts=[_verdict("pr_1", CourtSeat.WAR_MINISTER, PredictionStatus.MISS)],
        turn=2, country_id=CID,
    )
    cm = miss.change_for(CourtSeat.WAR_MINISTER)
    assert cm is not None and cm.misses == 1
    assert cm.trust_after < cm.trust_before


def test_indeterminate_moves_trust_nowhere() -> None:
    """§10.2：无法机械判定就记 INDETERMINATE，**不升不降**。"""
    cs = _court(trust=0.5)
    register_predictions(cs, [_pred("pr_1", CourtSeat.WAR_MINISTER)])
    app = TrustPolicy(_constants(forgetting=0.0)).apply(
        court_state=cs,
        verdicts=[_verdict("pr_1", CourtSeat.WAR_MINISTER, PredictionStatus.INDETERMINATE)],
        turn=2, country_id=CID,
    )
    ch = app.change_for(CourtSeat.WAR_MINISTER)
    assert ch is not None
    assert ch.indeterminate == 1
    assert ch.hits == 0 and ch.misses == 0
    assert ch.trust_after == ch.trust_before


def test_trust_is_clamped_into_configured_bounds() -> None:
    policy = TrustPolicy(_constants())
    cs = _court(trust=0.99)
    preds = [_pred(f"pr_{i}", CourtSeat.WAR_MINISTER) for i in range(6)]
    register_predictions(cs, preds)
    policy.apply(
        court_state=cs,
        verdicts=[
            _verdict(p.prediction_id, CourtSeat.WAR_MINISTER, PredictionStatus.HIT)
            for p in preds
        ],
        turn=2, country_id=CID,
    )
    assert cs.seats[CourtSeat.WAR_MINISTER].trust <= 1.0

    cs2 = _court(trust=0.01)
    preds2 = [_pred(f"pq_{i}", CourtSeat.WAR_MINISTER) for i in range(6)]
    register_predictions(cs2, preds2)
    policy.apply(
        court_state=cs2,
        verdicts=[
            _verdict(p.prediction_id, CourtSeat.WAR_MINISTER, PredictionStatus.MISS)
            for p in preds2
        ],
        turn=2, country_id=CID,
    )
    assert cs2.seats[CourtSeat.WAR_MINISTER].trust >= 0.0


# ---------------------------------------------------------------- §10.2 回读
def test_readback_records_before_and_after_without_leaking_internals() -> None:
    cs = _court(trust=0.5)
    register_predictions(cs, [_pred("pr_1", CourtSeat.WAR_MINISTER)])
    app = TrustPolicy(_constants()).apply(
        court_state=cs,
        verdicts=[_verdict("pr_1", CourtSeat.WAR_MINISTER, PredictionStatus.HIT)],
        turn=2, country_id=CID,
    )
    backs = app.readbacks_for(CourtSeat.WAR_MINISTER)
    assert backs, "应验后必须给出回读"
    rb = backs[0]
    assert rb.prediction_id == "pr_1"
    assert rb.status is PredictionStatus.HIT
    assert rb.trust_before != rb.trust_after
    assert len(rb.summary) <= READBACK_SUMMARY_MAX_CHARS
    assert "0.35" not in rb.summary, "不得泄露阳奉阴违概率"
    assert "0.9" not in rb.summary, "不得泄露执念真值"
    assert cs.seats[CourtSeat.WAR_MINISTER].last_readback is not None


def test_resolved_predictions_leave_pending_list() -> None:
    cs = _court()
    register_predictions(cs, [_pred("pr_1", CourtSeat.WAR_MINISTER)])
    TrustPolicy(_constants()).apply(
        court_state=cs,
        verdicts=[_verdict("pr_1", CourtSeat.WAR_MINISTER, PredictionStatus.HIT)],
        turn=2, country_id=CID,
    )
    remaining = [p.prediction_id for p in cs.seats[CourtSeat.WAR_MINISTER].pending_predictions]
    assert "pr_1" not in remaining, "已定论的预测不应再挂在待决列表里"


# ----------------------------------------------------------- §11.2 预测失效
def test_void_pending_predictions_marks_voided_and_keeps_source() -> None:
    cs = _court()
    register_predictions(
        cs, [_pred("pr_1", CourtSeat.WAR_MINISTER), _pred("pr_2", CourtSeat.WAR_MINISTER)]
    )
    seat_state = cs.seats[CourtSeat.WAR_MINISTER]
    voided, ids = void_pending_predictions(seat_state, turn=3, reason_code="REPLACED_TENURE")
    assert sorted(ids) == ["pr_1", "pr_2"]
    assert len(voided) == 2
    for p in voided:
        assert p.status is PredictionStatus.VOIDED
        assert p.source_memo_field, "失效也要保留来源字段，否则审计断链"
        assert p.verdict_reason_code == "REPLACED_TENURE"
    assert seat_state.pending_predictions == []
