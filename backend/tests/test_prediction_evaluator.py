"""结构化预测与三态应验单测（施工步骤 7 / §10.1 / §10.2）。

DoD 两条：自由文本案例必为 ``INDETERMINATE``；本模块不改任何信任数值。
"""
from __future__ import annotations

import os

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
    MINISTER_SEATS,
    CourtRuling,
    CourtSeat,
    PredictionStatus,
    RulingDisposition,
    SeatPrediction,
)
from app.domain.court_memos import WarMemo, WarMemoProposal
from app.domain.enums import (
    EventDomain,
    GovernmentStatus,
    SimulationStatus,
    TurnPhase,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.prediction_evaluator import (
    MACHINE_CHECKABLE_KINDS,
    RANGE_OPEN_HIGH,
    RANGE_OPEN_LOW,
    PredictionEvaluator,
    PredictionKind,
    PredictionVerdict,
    VerdictReason,
    build_predictions,
    prediction_id_for,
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
        id="sim_pred", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=0,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _constants() -> CourtConstants:
    return CourtConstants(
        trust=CourtTrustConstants(
            initial=0.5, minimum=0.0, maximum=1.0,
            hit_increment=0.05, miss_decrement=0.05,
            forgetting_rate=0.1, band_edges=[0.3, 0.7],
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


def _free_text_prediction() -> SeatPrediction:
    return SeatPrediction(
        prediction_id="pr_freetext",
        seat=CourtSeat.WAR_MINISTER,
        created_turn=1,
        due_turn=1,
        kind=PredictionKind.FREE_TEXT_CLAIM.value,
        metric="free_text",
        source_memo_field="risk_if_ignored",
        adopted_disposition=RulingDisposition.ADOPTED,
    )


# ------------------------------------------------------------- §2.7 确定性 id
def test_prediction_id_is_deterministic_and_prefixed() -> None:
    kw = dict(random_seed=42, turn=3, country_id=CID, seat=CourtSeat.WAR_MINISTER)
    a = prediction_id_for(index=0, **kw)
    b = prediction_id_for(index=0, **kw)
    c = prediction_id_for(index=1, **kw)
    assert a == b, "同参数必须得到同一个 id，否则回读对不上号"
    assert a != c, "同一席的第二条预测必须是另一个 id"
    assert a.startswith("pr_") and len(a) == 19


def test_prediction_id_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        prediction_id_for(
            random_seed=1, turn=1, country_id="", seat=CourtSeat.WAR_MINISTER, index=0
        )


# --------------------------------------------------- §10.2 自由文本不可机器判定
def test_free_text_is_never_machine_checkable() -> None:
    assert PredictionKind.FREE_TEXT_CLAIM not in MACHINE_CHECKABLE_KINDS
    for kind in PredictionKind:
        if kind is not PredictionKind.FREE_TEXT_CLAIM:
            assert kind in MACHINE_CHECKABLE_KINDS


def test_free_text_prediction_is_always_indeterminate() -> None:
    """DoD 核心：不得用关键词猜 RISK_IF_IGNORED / REPUTATION_COST。"""
    verdicts = PredictionEvaluator(_constants()).evaluate(
        predictions=[_free_text_prediction()],
        world=_world(), country_id=CID, turn=1,
    )
    assert len(verdicts) == 1
    v = verdicts[0]
    assert v.status is PredictionStatus.INDETERMINATE
    assert v.reason_code == VerdictReason.FREE_TEXT_NOT_MACHINE_CHECKABLE.value
    assert v.evidence_event_ids == ()
    assert v.status is not PredictionStatus.HIT
    assert v.status is not PredictionStatus.MISS


def test_partially_adopted_prediction_is_neutral_for_trust() -> None:
    """逐席 PARTIAL 无法映射到具体预测，必须中立结案而非记命中/落空。"""
    pred = SeatPrediction(
        prediction_id="pr_partial",
        seat=CourtSeat.WAR_MINISTER,
        created_turn=1,
        due_turn=1,
        kind=PredictionKind.WAR_ACTION_EXECUTED.value,
        subject_ids=[],
        metric="action:MOBILIZE",
        source_memo_field="PROPOSED_ACTION_1",
        adopted_disposition=RulingDisposition.PARTIAL,
    )
    verdict = PredictionEvaluator(_constants()).evaluate(
        predictions=[pred], world=_world(), country_id=CID, turn=1
    )[0]
    assert verdict.status is PredictionStatus.INDETERMINATE
    assert verdict.reason_code == VerdictReason.PARTIALLY_ADOPTED_BY_MONARCH.value


# ------------------------------------------------------------------ 纯函数语义
def test_evaluate_does_not_mutate_predictions() -> None:
    """评估器是纯的：它只返回裁定，不写回预测，更不碰信任。"""
    pred = _free_text_prediction()
    before = pred.model_dump()
    PredictionEvaluator(_constants()).evaluate(
        predictions=[pred], world=_world(), country_id=CID, turn=1,
    )
    assert pred.model_dump() == before
    assert pred.status is PredictionStatus.PENDING


# -------------------------------------------------------- 半开区间哨兵可序列化
def test_open_range_survives_json_round_trip() -> None:
    """用 ±1e18 而不是 ±inf：pydantic 会把 inf 序列化成 null，快照就读不回来。"""
    pred = SeatPrediction(
        prediction_id="pr_range", seat=CourtSeat.FINANCE_MINISTER,
        created_turn=1, due_turn=2, kind=PredictionKind.FINANCE_TREASURY_BAND.value,
        metric="treasury", source_memo_field="deficit_verdict",
        adopted_disposition=RulingDisposition.ADOPTED,
        expected_range=(RANGE_OPEN_LOW, RANGE_OPEN_HIGH),
    )
    back = SeatPrediction.model_validate_json(pred.model_dump_json())
    assert back.expected_range is not None
    assert back.expected_range == (RANGE_OPEN_LOW, RANGE_OPEN_HIGH)


# ------------------------------------------------------------ §10.2 军务预测抽取
def test_build_predictions_extracts_war_action() -> None:
    memo = WarMemo(
        seat=CourtSeat.WAR_MINISTER, urgency=3,
        proposals=[WarMemoProposal(action="ASSAULT", target="borealis", commitment=0.4)],
        budget_request_gold=0, budget_request_manpower=0,
    )
    preds = build_predictions(
        memos={CourtSeat.WAR_MINISTER: memo},
        ruling=CourtRuling(
            dispositions={s: RulingDisposition.ADOPTED for s in MINISTER_SEATS},
            reason="test",
        ),
        world=_world(), country_id=CID, turn=1, constants=_constants(),
    )
    war = [p for p in preds if p.kind == PredictionKind.WAR_ACTION_EXECUTED.value]
    assert war, "军务席应至少产出一条动作预测"
    p = war[0]
    assert p.metric == "action:ASSAULT"
    assert p.seat is CourtSeat.WAR_MINISTER
    assert p.status is PredictionStatus.PENDING
    assert p.adopted_disposition is RulingDisposition.ADOPTED
    assert p.prediction_id.startswith("pr_")


def test_sick_seat_produces_no_predictions() -> None:
    """称病（memo 为 None）的席位本回合没有任何断言，不得凭空造预测。"""
    preds = build_predictions(
        memos={s: None for s in MINISTER_SEATS},
        ruling=None, world=_world(), country_id=CID, turn=1, constants=_constants(),
    )
    assert preds == []


def test_verdict_resolved_means_not_pending() -> None:
    """``resolved`` 的语义是「已结案」，即非 PENDING。"""
    def _v(status: PredictionStatus) -> PredictionVerdict:
        return PredictionVerdict(
            prediction_id="pr_x", seat=CourtSeat.WAR_MINISTER, status=status,
            evidence_event_ids=(), reason_code="NOT_DUE", evaluated_turn=2,
        )

    assert _v(PredictionStatus.HIT).resolved is True
    assert _v(PredictionStatus.MISS).resolved is True
    assert _v(PredictionStatus.INDETERMINATE).resolved is True
    assert _v(PredictionStatus.VOIDED).resolved is True
    assert _v(PredictionStatus.PENDING).resolved is False



# ------------------------------------------------------ Regression: all mechanical judge branches
def _foreign_prediction(*, due_turn: int = 3, evidence: list[str] | None = None) -> SeatPrediction:
    return SeatPrediction(
        prediction_id="pr_foreign",
        seat=CourtSeat.FOREIGN_MINISTER,
        created_turn=1,
        due_turn=due_turn,
        kind=PredictionKind.FOREIGN_TOP_THREAT_HOSTILE.value,
        subject_ids=["borealis"],
        metric="top_threat_hostility",
        source_memo_field="THREAT_RANKING",
        adopted_disposition=RulingDisposition.UNSTATED,
        evidence_event_ids=evidence or [],
    )


def _hostile_event(*, event_type: str, turn: int, numeric_impact: dict | None = None) -> DomainEvent:
    return DomainEvent(
        id=f"ev_{event_type.replace('.', '_')}_{turn}",
        simulation_id="sim_pred",
        turn=turn,
        sequence=0,
        phase=TurnPhase.DIPLOMACY,
        domain=EventDomain.WAR,
        type=event_type,
        actor_country_ids=["borealis"],
        subject_ids=["war_test", CID],
        description="structured hostile act",
        numeric_impact=numeric_impact or {"attackers": ["borealis"], "defenders": [CID]},
        visibility=EventVisibility.public(),
    )


def test_foreign_threat_prediction_hits_on_attributable_hostile_event() -> None:
    """回归线上事故：外务预测进入 AFTERMATH 时必须可机械判定，不能中断整回合。"""
    pred = _foreign_prediction(due_turn=3)
    event = _hostile_event(event_type="war.declared", turn=1)

    verdict = PredictionEvaluator(_constants()).evaluate(
        predictions=[pred], world=_world(), country_id=CID, turn=1, events=[event]
    )[0]

    assert verdict.status is PredictionStatus.HIT
    assert verdict.reason_code == VerdictReason.HOSTILE_ACT_OBSERVED.value
    assert verdict.evidence_event_ids == (event.id,)


def test_foreign_threat_prediction_waits_then_misses_when_window_closes() -> None:
    """外务排名没有敌对证据时，在观察窗口结束前保持待决；到期才判落空。"""
    pred = _foreign_prediction(due_turn=3)
    evaluator = PredictionEvaluator(_constants())

    pending = evaluator.evaluate(
        predictions=[pred], world=_world(), country_id=CID, turn=2
    )[0]
    closed = evaluator.evaluate(
        predictions=[pred], world=_world(), country_id=CID, turn=3
    )[0]

    assert pending.status is PredictionStatus.PENDING
    assert pending.reason_code == VerdictReason.NOT_DUE.value
    assert closed.status is PredictionStatus.MISS
    assert closed.reason_code == VerdictReason.WINDOW_CLOSED_NO_HOSTILITY.value


def test_foreign_threat_prediction_recognizes_control_transfer_payload() -> None:
    """领土转移只把旧控制者放进 numeric_impact 时，也必须能归因到受害国。"""
    pred = _foreign_prediction(due_turn=3)
    event = _hostile_event(
        event_type="war.region_control_changed",
        turn=1,
        numeric_impact={"old_controller": CID, "new_controller": "borealis"},
    )
    event.subject_ids = ["region_test"]

    verdict = PredictionEvaluator(_constants()).evaluate(
        predictions=[pred], world=_world(), country_id=CID, turn=1, events=[event]
    )[0]

    assert verdict.status is PredictionStatus.HIT
    assert verdict.evidence_event_ids == (event.id,)


@pytest.mark.parametrize(
    ("actual", "expected", "status", "reason"),
    [
        (GovernmentStatus.STABLE, GovernmentStatus.STABLE, PredictionStatus.HIT,
         VerdictReason.VERDICT_MATCHED),
        (GovernmentStatus.CRISIS, GovernmentStatus.STABLE, PredictionStatus.MISS,
         VerdictReason.VERDICT_MISMATCHED),
    ],
)
def test_government_status_prediction_is_mechanically_evaluated(
    actual: GovernmentStatus,
    expected: GovernmentStatus,
    status: PredictionStatus,
    reason: VerdictReason,
) -> None:
    world = _world()
    world.countries[CID].government_status = actual
    pred = SeatPrediction(
        prediction_id=f"pr_government_{actual.value}_{expected.value}",
        seat=CourtSeat.INTERIOR_MINISTER,
        created_turn=1,
        due_turn=1,
        kind=PredictionKind.INTERIOR_GOVERNMENT_STATUS.value,
        metric=f"government_status:{expected.value}",
        source_memo_field="STABILITY_FORECAST",
        adopted_disposition=RulingDisposition.UNSTATED,
    )

    verdict = PredictionEvaluator(_constants()).evaluate(
        predictions=[pred], world=world, country_id=CID, turn=1
    )[0]

    assert verdict.status is status
    assert verdict.reason_code == reason.value


def test_legacy_treasury_band_is_dispatched_as_machine_checkable() -> None:
    """枚举承诺为可机械判定的旧财政类型不能悄然落入 generic PENDING。"""
    world = _world()
    treasury = float(world.countries[CID].treasury)
    pred = SeatPrediction(
        prediction_id="pr_treasury_band",
        seat=CourtSeat.FINANCE_MINISTER,
        created_turn=1,
        due_turn=1,
        kind=PredictionKind.FINANCE_TREASURY_BAND.value,
        metric="treasury",
        source_memo_field="DEFICIT_FORECAST",
        adopted_disposition=RulingDisposition.UNSTATED,
        expected_range=(treasury, treasury),
    )

    verdict = PredictionEvaluator(_constants()).evaluate(
        predictions=[pred], world=world, country_id=CID, turn=1
    )[0]

    assert verdict.status is PredictionStatus.HIT
    assert verdict.reason_code == VerdictReason.IN_BAND.value
