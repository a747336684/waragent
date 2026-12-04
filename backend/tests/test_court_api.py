"""朝廷玩家安全投影单测（施工步骤 8 / §12.2 / §14.1 / §17.3）。

注意：沙盒无网络，``fastapi`` 不可导入。本文件只测纯 Python 的
``app.api._projections`` 投影层，**不得**导入 ``app.api.court`` 路由。
"""
from __future__ import annotations

from app.api._projections import (
    COURT_REDACTED_DEVIATION_FIELDS,
    project_court_minute,
    project_court_state,
    project_trust_readback,
)
from app.domain.court import (
    COURT_SEAT_ORDER,
    CourtBelief,
    CourtPerson,
    CourtSeat,
    CourtSeatState,
    CourtState,
    DeviationKind,
    PredictionStatus,
    SeatOutcome,
    SeatPersona,
    TrustReadback,
)
from app.domain.court_memos import AdvisoryLimits, LimitSource, WarMemo, WarMemoProposal
from app.domain.execution import ExecutionDeviation
from app.domain.models import Persona
from app.engine.court_minutes import build_court_minute

CID = "asteria"
SIM = "sim_api"
RAW_TRUST = 0.4242

ALLOWED_STATE_KEYS = {"country_id", "schema_version", "seats"}
ALLOWED_SEAT_KEYS = {
    "seat", "incumbent_name", "trust_band", "tenure_turns", "last_readback",
}


class _Result:
    def __init__(self, seat: CourtSeat, memo, outcome: SeatOutcome, reason: str = "") -> None:
        self.seat = seat
        self.memo = memo
        self.outcome = outcome
        self.reason = reason


def _person(seat: CourtSeat, tag: str = "in") -> CourtPerson:
    b1 = CourtBelief(key=f"{seat.value}_core", value=0.5)
    b2 = CourtBelief(key=f"{seat.value}_side", value=0.5)
    return CourtPerson(
        person_id=f"{tag}_{seat.value}", display_name=f"官员_{seat.value}",
        eligible_seat=seat,
        persona=SeatPersona(
            persona_id=f"persona_{tag}_{seat.value}", beliefs=(b1, b2),
            temperament_tags=("stern", "bold"), obsession_belief_key=b1.key,
            obsession_strength=0.87,
        ),
        monarch_persona=(
            Persona(
                risk_tolerance=0.5, diplomatic_style="balanced",
                aggression=0.5, honor_commitments=0.5,
            )
            if seat is CourtSeat.MONARCH else None
        ),
    )


def _court() -> CourtState:
    return CourtState(
        country_id=CID,
        seats={
            s: CourtSeatState(incumbent=_person(s), trust=RAW_TRUST, tenure_turns=3)
            for s in COURT_SEAT_ORDER
        },
        candidate_pool={s: [_person(s, "cand")] for s in COURT_SEAT_ORDER},
    )


def _readback() -> TrustReadback:
    return TrustReadback(
        seat=CourtSeat.WAR_MINISTER, turn=2, prediction_id="pr_1",
        status=PredictionStatus.HIT, evidence_event_ids=("ev_1",),
        trust_before=0.42, trust_after=0.47, summary="上回合断言应验",
    )


def _minute():
    limits = AdvisoryLimits(
        finance_gold=1000, finance_manpower=500, finance_food=200,
        finance_source=LimitSource.MEMO,
        interior_manpower=400, interior_source=LimitSource.MEMO,
        stability_cost=0.05, stability_cost_source=LimitSource.MEMO,
    )
    memo = WarMemo(
        seat=CourtSeat.WAR_MINISTER, urgency=4,
        proposals=[WarMemoProposal(action="ASSAULT", target="borealis", commitment=0.4)],
        budget_request_gold=0, budget_request_manpower=0,
    )
    deviation = ExecutionDeviation(
        seat=CourtSeat.WAR_MINISTER, kind=DeviationKind.WAR_OVERCOMMIT,
        triggered=True, applied=True, reason_code="WAR_OVERCOMMIT",
        before="0.30", after="0.40",
        rng_seed="deadbeefcafe", rng_roll=0.1234,
    )
    return build_court_minute(
        simulation_id=SIM, country_id=CID, turn=2, session_id="cs_api",
        seat_results={
            CourtSeat.WAR_MINISTER: _Result(
                CourtSeat.WAR_MINISTER, memo, SeatOutcome.COMPLETED
            ),
            CourtSeat.FINANCE_MINISTER: _Result(
                CourtSeat.FINANCE_MINISTER, None, SeatOutcome.SICK, "超时"
            ),
            CourtSeat.FOREIGN_MINISTER: _Result(
                CourtSeat.FOREIGN_MINISTER, None, SeatOutcome.SICK, "超时"
            ),
            CourtSeat.INTERIOR_MINISTER: _Result(
                CourtSeat.INTERIOR_MINISTER, None, SeatOutcome.SICK, "超时"
            ),
        },
        limits=limits, ruling=None, official_command_id="cmd_api",
        deviations=[deviation], readbacks=[_readback()],
    )


def _walk(node):
    """递归展平投影结果，用于全树扫描泄露。"""
    if isinstance(node, dict):
        for k, v in node.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk(item)


# --------------------------------------------------- 沙盒约束：不能碰 fastapi
def test_projection_layer_is_pure_python() -> None:
    import app.api._projections as mod

    with open(mod.__file__, encoding="utf-8") as fh:
        assert "fastapi" not in fh.read(), "投影层不得依赖 fastapi"


# ----------------------------------------------- §14.1 court-state 白名单
def test_project_court_state_exposes_only_whitelisted_fields() -> None:
    out = project_court_state(_court())
    assert set(out) == ALLOWED_STATE_KEYS
    assert out["country_id"] == CID
    assert out["seats"], "应当返回在任席位"
    for seat in out["seats"]:
        assert set(seat) == ALLOWED_SEAT_KEYS


def test_project_court_state_never_leaks_internals() -> None:
    """§14.1：不返回执念强度、候补池、内部随机值。"""
    out = project_court_state(_court())
    keys = {k for k, _ in _walk(out)}
    for banned in (
        "trust", "candidate_pool", "obsession_strength", "persona",
        "beliefs", "private_memories", "pending_predictions", "person_id",
    ):
        assert banned not in keys, f"{banned} 不得出现在玩家投影里"
    values = [v for _, v in _walk(out) if isinstance(v, float)]
    assert RAW_TRUST not in values, "不得返回信任原始浮点值"


def test_trust_band_is_a_label_not_a_number() -> None:
    out = project_court_state(_court())
    for seat in out["seats"]:
        assert isinstance(seat["trust_band"], str)
        assert isinstance(seat["tenure_turns"], int)


# --------------------------------------------------------- §10.2 回读投影
def test_project_trust_readback_uses_bands_and_direction() -> None:
    out = project_trust_readback(_readback())
    assert out is not None
    assert out["prediction_id"] == "pr_1"
    assert "trust_before_band" in out and "trust_after_band" in out
    assert out["trust_direction"] in {"上升", "下降", "持平"}
    assert "trust_before" not in out, "不得返回原始信任值"
    assert "trust_after" not in out


def test_project_trust_readback_of_none_is_none() -> None:
    assert project_trust_readback(None) is None


# ------------------------------------------------------- §12.2 纪要投影
def test_redacted_deviation_fields_are_declared() -> None:
    assert COURT_REDACTED_DEVIATION_FIELDS == ("rng_seed", "rng_roll")


def test_project_court_minute_strips_rng_fields() -> None:
    """内部随机值只留在库里审计，不进玩家接口。"""
    out = project_court_minute(_minute())
    assert out["deviations"], "本例有一条偏移，不应被整条丢掉"
    keys = {k for k, _ in _walk(out)}
    for banned in COURT_REDACTED_DEVIATION_FIELDS:
        assert banned not in keys, f"{banned} 不得出现在玩家投影里"
    values = {str(v) for _, v in _walk(out)}
    assert "deadbeefcafe" not in values


def test_project_court_minute_keeps_the_five_sections() -> None:
    out = project_court_minute(_minute())
    for key in ("memo_summaries", "advisory_lines", "ruling", "deviations", "readbacks"):
        assert key in out, f"纪要缺了「{key}」一段"
    assert out["turn"] == 2 and out["country_id"] == CID


# ------------------------------------------------ §11.2 / §12.2 人事更替信任脱敏（G3 追加）
from app.api._projections import COURT_REDACTED_REPLACEMENT_FIELDS
from app.domain.court import ReplacementRecord, ReplacementReason


def _minute_with_replacement():
    """一份带人事更替记录的纪要：更替里含 trust_after_reset 内部真值。"""
    limits = AdvisoryLimits(
        finance_gold=1000, finance_manpower=500, finance_food=200,
        finance_source=LimitSource.MEMO,
        interior_manpower=400, interior_source=LimitSource.MEMO,
        stability_cost=0.05, stability_cost_source=LimitSource.MEMO,
    )
    memo = WarMemo(
        seat=CourtSeat.WAR_MINISTER, urgency=4,
        proposals=[WarMemoProposal(action="ASSAULT", target="borealis", commitment=0.4)],
        budget_request_gold=0, budget_request_manpower=0,
    )
    rec = ReplacementRecord(
        seat=CourtSeat.WAR_MINISTER,
        reason=ReplacementReason.LOSS_OF_TRUST,
        turn=2,
        outgoing_person_id="old_war",
        incoming_person_id="new_war",
        outgoing_tenure_turns=5,
        trust_after_reset=0.317,
    )
    return build_court_minute(
        simulation_id=SIM, country_id=CID, turn=2, session_id="cs_repl",
        seat_results={
            CourtSeat.WAR_MINISTER: _Result(CourtSeat.WAR_MINISTER, memo, SeatOutcome.COMPLETED),
            CourtSeat.FINANCE_MINISTER: _Result(CourtSeat.FINANCE_MINISTER, None, SeatOutcome.SICK, "timeout"),
            CourtSeat.FOREIGN_MINISTER: _Result(CourtSeat.FOREIGN_MINISTER, None, SeatOutcome.SICK, "timeout"),
            CourtSeat.INTERIOR_MINISTER: _Result(CourtSeat.INTERIOR_MINISTER, None, SeatOutcome.SICK, "timeout"),
        },
        limits=limits, ruling=None, official_command_id="cmd_repl",
        replacements=[rec],
    )


def test_redacted_replacement_fields_are_declared() -> None:
    assert COURT_REDACTED_REPLACEMENT_FIELDS == ("trust_after_reset",)


def test_project_court_minute_redacts_trust_after_reset() -> None:
    """§11.2：换人后的信任重置真值只留库里审计，不进玩家投影。"""
    out = project_court_minute(_minute_with_replacement())
    assert out["replacements"], "本例有一次更替，不应被整条丢掉"
    keys = {k for k, _ in _walk(out)}
    for banned in COURT_REDACTED_REPLACEMENT_FIELDS:
        assert banned not in keys, f"{banned} 不得出现在玩家投影里"
    values = {str(v) for _, v in _walk(out)}
    assert "0.317" not in values
    repl = out["replacements"][0]
    assert repl["seat"] == CourtSeat.WAR_MINISTER.value
    assert repl["reason"] == ReplacementReason.LOSS_OF_TRUST.value
