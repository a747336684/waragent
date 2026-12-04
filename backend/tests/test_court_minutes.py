"""朝会纪要单测（施工步骤 8 / §12.1 / §12.2）。

固定五段：奏报摘要 / 两条线 / 君主裁断 / 越线与执行偏移 / 上回合回读。
"""
from __future__ import annotations

import pytest

from app.domain.court import (
    MINISTER_SEATS,
    CourtRuling,
    CourtSeat,
    RulingDisposition,
    SeatOutcome,
)
from app.domain.court_memos import AdvisoryLimits, LimitSource, WarMemo, WarMemoProposal
from app.engine.court_minutes import (
    advisory_line_texts,
    build_court_minute,
    minute_id_for,
)

CID = "asteria"
SIM = "sim_minutes"


class _Result:
    """鸭子类型的席位结果存根（``build_court_minute`` 只读这几个属性）。"""

    def __init__(self, seat: CourtSeat, memo, outcome: SeatOutcome, reason: str = "") -> None:
        self.seat = seat
        self.memo = memo
        self.outcome = outcome
        self.reason = reason


def _war_memo() -> WarMemo:
    return WarMemo(
        seat=CourtSeat.WAR_MINISTER, urgency=4, stance="主战",
        assessment="东线可突破", risk_if_ignored="错过战机",
        to_monarch="请准出兵",
        proposals=[WarMemoProposal(action="ASSAULT", target="borealis", commitment=0.4)],
        budget_request_gold=0, budget_request_manpower=0,
    )


def _seat_results() -> dict:
    return {
        CourtSeat.WAR_MINISTER: _Result(
            CourtSeat.WAR_MINISTER, _war_memo(), SeatOutcome.COMPLETED
        ),
        CourtSeat.FINANCE_MINISTER: _Result(
            CourtSeat.FINANCE_MINISTER, None, SeatOutcome.SICK, "两次解析失败"
        ),
        CourtSeat.FOREIGN_MINISTER: _Result(
            CourtSeat.FOREIGN_MINISTER, None, SeatOutcome.SICK, "超时"
        ),
        CourtSeat.INTERIOR_MINISTER: _Result(
            CourtSeat.INTERIOR_MINISTER, None, SeatOutcome.SICK, "超时"
        ),
        CourtSeat.MONARCH: _Result(CourtSeat.MONARCH, None, SeatOutcome.COMPLETED),
    }


def _limits(*, known: bool = True) -> AdvisoryLimits:
    if known:
        return AdvisoryLimits(
            finance_gold=1000, finance_manpower=500, finance_food=200,
            finance_source=LimitSource.MEMO,
            interior_manpower=400, interior_source=LimitSource.MEMO,
            stability_cost=0.05, stability_cost_source=LimitSource.MEMO,
        )
    return AdvisoryLimits(
        finance_gold=None, finance_manpower=None, finance_food=None,
        finance_source=LimitSource.UNKNOWN,
        interior_manpower=None, interior_source=LimitSource.UNKNOWN,
        stability_cost=None, stability_cost_source=LimitSource.UNKNOWN,
    )


def _minute(*, turn: int = 1, ruling=None, known_limits: bool = True, **kwargs):
    return build_court_minute(
        simulation_id=SIM, country_id=CID, turn=turn, session_id="cs_test",
        seat_results=_seat_results(), limits=_limits(known=known_limits),
        ruling=ruling, official_command_id="cmd_1", **kwargs,
    )


# ------------------------------------------------------------- 确定性纪要 id
def test_minute_id_is_deterministic_and_prefixed() -> None:
    kw = dict(simulation_id=SIM, turn=3, country_id=CID)
    a = minute_id_for(**kw)
    assert a == minute_id_for(**kw)
    assert a != minute_id_for(simulation_id=SIM, turn=4, country_id=CID)
    assert a.startswith("cm_")


def test_same_turn_same_country_yields_one_minute_id() -> None:
    """§16.2-7：同回合同国只能有一份纪要，id 相同才能靠 REPLACE 幂等。"""
    assert _minute(turn=2).id == _minute(turn=2).id


def test_turn_zero_is_rejected() -> None:
    """AdvisoryLineReport.turn 是 ge=1，纪要不存在第 0 回合。"""
    with pytest.raises(ValueError):
        _minute(turn=0)


# ------------------------------------------------------------ §12.1 固定五段
def test_minute_carries_all_five_sections() -> None:
    m = _minute()
    assert m.memo_summaries, "第一段：奏报摘要"
    assert m.advisory_lines is not None, "第二段：两条线"
    assert m.ruling is not None, "第三段：君主裁断"
    assert m.deviations == [], "第四段：越线与执行偏移（本例无）"
    assert m.readbacks == [], "第五段：上回合回读（本例无）"
    assert m.simulation_id == SIM and m.country_id == CID


def test_ledger_changes_stay_in_fourth_section_and_at_most_two_lines() -> None:
    m = _minute(ledger_change_lines=["历史账：甲。", "历史账：乙。", "历史账：丙。"])
    assert m.ledger_change_lines == ["历史账：甲。", "历史账：乙。"]


def test_memo_summaries_exclude_monarch_and_are_one_per_minister() -> None:
    m = _minute()
    seats = [s.seat for s in m.memo_summaries]
    assert CourtSeat.MONARCH not in seats, "君主不是奏报人"
    assert sorted(s.value for s in seats) == sorted(s.value for s in MINISTER_SEATS)
    assert len(seats) == len(set(seats)), "每席只能一条摘要"


def test_sick_seat_summary_has_no_urgency() -> None:
    """§12.1：称病不得省略，但也不得凭空给个急迫度。"""
    m = _minute()
    sick = [s for s in m.memo_summaries if s.outcome is SeatOutcome.SICK]
    assert sick, "本例应有称病席位"
    for s in sick:
        assert s.urgency is None


def test_summaries_sorted_by_urgency_desc() -> None:
    m = _minute()
    urgencies = [s.urgency for s in m.memo_summaries if s.urgency is not None]
    assert urgencies == sorted(urgencies, reverse=True)


def test_war_summary_records_system_derived_mobilization_estimate() -> None:
    results = _seat_results()
    memo = _war_memo().model_copy(
        update={
            "budget_request_gold": 260,
            "budget_request_manpower": 478,
            "estimated_mobilization_gold": 24,
            "estimated_mobilization_stability_cost": 0.03,
        }
    )
    results[CourtSeat.WAR_MINISTER] = _Result(
        CourtSeat.WAR_MINISTER, memo, SeatOutcome.COMPLETED
    )
    minute = build_court_minute(
        simulation_id=SIM,
        country_id=CID,
        turn=1,
        session_id="cs_estimate",
        seat_results=results,
        limits=_limits(),
        ruling=None,
        official_command_id="cmd_estimate",
    )
    summary = next(s for s in minute.memo_summaries if s.seat is CourtSeat.WAR_MINISTER)
    assert "请款：金 260" in summary.request_or_limit_lines
    assert (
        "系统核算动员：新增征召 478，金 24，稳定损失 0.03"
        in summary.request_or_limit_lines
    )


# ---------------------------------------------------------- §12.1 君主裁断段
def test_missing_ruling_marks_all_ministers_unstated() -> None:
    m = _minute(ruling=None)
    assert set(m.ruling.dispositions) == set(MINISTER_SEATS)
    assert all(d is RulingDisposition.UNSTATED for d in m.ruling.dispositions.values())


def test_ruling_dispositions_never_include_monarch() -> None:
    ruling = CourtRuling(
        dispositions={s: RulingDisposition.ADOPTED for s in MINISTER_SEATS},
        reason="准奏",
    )
    m = _minute(ruling=ruling)
    assert CourtSeat.MONARCH not in m.ruling.dispositions
    assert m.ruling.official_command_id == "cmd_1"


# -------------------------------------------------------- §8.1 未知不得冒充 0
def test_unknown_limits_render_as_unknown_not_zero() -> None:
    texts = advisory_line_texts(_limits(known=False))
    joined = "".join(texts)
    assert "未知" in joined, "未知项必须写「未知」"
    assert " 0 " not in joined, "不得用 0 冒充未知"


def test_known_limits_render_numbers() -> None:
    joined = "".join(advisory_line_texts(_limits(known=True)))
    assert "1000" in joined
    assert "1000.0" not in joined, "整数不该拖个 .0 尾巴"
