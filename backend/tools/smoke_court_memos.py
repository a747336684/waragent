"""君主 [COURT_MEMOS] 段冒烟。

用法（在 backend/ 下）：
    PYTHONPATH=. python3 tools/smoke_court_memos.py

验收并集：四席各出现恰好一次；有奏报的席位按急迫度在前；称病未奏堆在末尾
而不是跳过；UNKNOWN 额度写「未知」不伪造 0；段尾指向 RULING_REASON。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app.agents.seat_prompt_renderer import (  # noqa: E402
    ABSENT_LINE,
    SEAT_TITLE,
    render_court_memos_block,
)
from app.domain.court import CourtSeat, SeatOutcome  # noqa: E402
from app.domain.court_memos import (  # noqa: E402
    AdvisoryLimits,
    LimitSource,
    WarMemo,
    WarMemoProposal,
)

MINISTERS = (
    CourtSeat.WAR_MINISTER,
    CourtSeat.FINANCE_MINISTER,
    CourtSeat.FOREIGN_MINISTER,
    CourtSeat.INTERIOR_MINISTER,
)


class _Result:
    def __init__(self, seat, memo=None, outcome=SeatOutcome.SICK, reason="timeout"):
        self.seat = seat
        self.memo = memo
        self.outcome = outcome
        self.reason = reason


def _war_memo(urgency: int = 4) -> WarMemo:
    return WarMemo(
        seat=CourtSeat.WAR_MINISTER,
        urgency=urgency,
        proposals=[WarMemoProposal(action="ASSAULT", target="borealis", commitment=0.4)],
        budget_request_gold=0,
        budget_request_manpower=0,
    )


def main() -> int:
    failures: list[str] = []
    war = _Result(
        CourtSeat.WAR_MINISTER,
        memo=_war_memo(urgency=5),
        outcome=SeatOutcome.COMPLETED,
        reason="",
    )
    results = [
        _Result(CourtSeat.FINANCE_MINISTER),
        war,
        _Result(CourtSeat.FOREIGN_MINISTER),
        _Result(CourtSeat.INTERIOR_MINISTER),
    ]
    limits = AdvisoryLimits(
        finance_gold=None,
        finance_manpower=None,
        finance_food=None,
        finance_source=LimitSource.UNKNOWN,
        interior_manpower=None,
        interior_source=LimitSource.UNKNOWN,
        stability_cost=None,
        stability_cost_source=LimitSource.UNKNOWN,
    )
    block = render_court_memos_block(results, limits=limits)
    print(f"chars={len(block)}")
    if not block.startswith("[COURT_MEMOS]"):
        failures.append("必须以 [COURT_MEMOS] 开头")
    for seat in MINISTERS:
        if block.count(SEAT_TITLE[seat]) != 1:
            failures.append(f"{seat.value} 必须出现恰好一次")
    war_pos = block.index(SEAT_TITLE[CourtSeat.WAR_MINISTER])
    for sick in (
        CourtSeat.FINANCE_MINISTER,
        CourtSeat.FOREIGN_MINISTER,
        CourtSeat.INTERIOR_MINISTER,
    ):
        if war_pos >= block.index(SEAT_TITLE[sick]):
            failures.append("称病席位必须排在有奏报的席位之后")
    if block.count("称病未奏") != 3:
        failures.append("三席称病必须显式写出，不得跳过")
    if block.count(ABSENT_LINE) != 3:
        failures.append("称病席位必须附缺席提示")
    if "未知" not in block:
        failures.append("UNKNOWN 额度必须写「未知」")
    if "RULING_REASON" not in block:
        failures.append("段尾必须指向 RULING_REASON")
    if failures:
        print("FAIL")
        for item in failures:
            print(" -", item)
        return 1
    print("OK: 君主朝议段断言全过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
