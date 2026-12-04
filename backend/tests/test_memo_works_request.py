"""内政奏报文明层三行的容错与降级测试（冻结契约 §5.1）。

契约点名要求的三个用例——**未知格、超量、重复格**——必须在本文件里逐个立住；
另加优先级越界、设施名不认得、整行乱码三条降级边界，以及
``BUDGET_REQUEST`` / ``RESEARCH_FOCUS`` 的席位专属语法。

最后一组是兼容门：``civ_enabled=False`` 时三行**根本不解析**，也不得多出
一条告警——否则 B0 的每一份内政奏报都会被污上噪声。
"""
from app.agents.memo_parser import parse
from app.agents.memo_validator import MemoContext, validate_memo
from app.domain.court import CourtSeat
from app.domain.enums import FacilityKind

_HEAD = (
    "SEAT: INTERIOR_MINISTER",
    "STANCE: 民力尚可",
    "ASSESSMENT: 今年秋稿尚丰",
    "MOBILIZATION_LIMIT: manpower=1000 | stability_cost=0.10",
    "STABILITY_FORECAST: turns=3 | verdict=STABLE",
    "FACTION_MOOD: NONE",
    "LONG_TERM_NOTE: NONE",
)
_TAIL = (
    "URGENCY: 3",
    "RISK_IF_IGNORED: 民力耗竭",
    "TO_MONARCH: 请准营造",
)

KNOWN_CELLS = frozenset({"0,0", "1,1", "2,2", "3,3"})
KNOWN_TECHS = frozenset({"IRON_WORKING", "CROP_ROTATION"})


def _memo(
    *,
    budget: str = "gold_works=100 | gold_research=50",
    works: str = "NONE",
    research: str = "tech=NONE | share=0.00",
) -> str:
    lines = list(_HEAD)
    lines.append(f"BUDGET_REQUEST: {budget}")
    lines.append(f"PROPOSED_WORKS: {works}")
    lines.append(f"RESEARCH_FOCUS: {research}")
    lines.extend(_TAIL)
    body = "\n".join(lines)
    return f"<MEMO>\n{body}\n</MEMO>"


def _validate(text: str, *, civ_enabled: bool = True, limit: int = 3, techs=KNOWN_TECHS):
    context = MemoContext(
        seat=CourtSeat.INTERIOR_MINISTER,
        stock_manpower=5000,
        stock_gold=2000,
        civ_enabled=civ_enabled,
        max_proposed_works_per_turn=limit,
        known_cell_keys=KNOWN_CELLS,
        researchable_tech_ids=techs,
    )
    return validate_memo(parse(text), context=context)


# ---------------------------------------------------------------- PROPOSED_WORKS
def test_works_happy_path_keeps_order_and_priority():
    memo = _validate(_memo(works="GRANARY@0,0#2 | ROAD@1,1#1"))
    assert [(w.facility, w.cell_key, w.priority) for w in memo.proposed_works] == [
        (FacilityKind.GRANARY, "0,0", 2),
        (FacilityKind.ROAD, "1,1", 1),
    ]
    assert memo.normalization_warnings == []


def test_works_unknown_cell_is_kept_with_empty_key():
    # 未知格**不丢项**：置空串交给世界层，由 A 回一张 BLOCKED 单（契约 §5.1）。
    memo = _validate(_memo(works="GRANARY@9,9#1"))
    assert len(memo.proposed_works) == 1
    assert memo.proposed_works[0].cell_key == ""
    assert "UNKNOWN_TARGET:PROPOSED_WORKS:9,9" in memo.normalization_warnings


def test_works_over_limit_is_dropped():
    memo = _validate(
        _memo(works="GRANARY@0,0#1 | ROAD@1,1#1 | MARKET@2,2#1 | WORKSHOP@3,3#1"),
        limit=3,
    )
    assert len(memo.proposed_works) == 3
    assert "DROPPED_OVER_LIMIT:PROPOSED_WORKS:WORKSHOP@3,3#1" in memo.normalization_warnings


def test_works_duplicate_cell_keeps_first():
    memo = _validate(_memo(works="GRANARY@0,0#1 | WORKSHOP@0,0#2"))
    assert [(w.facility, w.priority) for w in memo.proposed_works] == [
        (FacilityKind.GRANARY, 1)
    ]
    assert "DUPLICATE_CELL:PROPOSED_WORKS:0,0" in memo.normalization_warnings


def test_works_priority_is_clamped_not_dropped():
    memo = _validate(_memo(works="GRANARY@0,0#9"))
    assert [w.priority for w in memo.proposed_works] == [3]
    assert "CLAMPED:PROPOSED_WORKS.priority:9->3" in memo.normalization_warnings


def test_works_missing_priority_defaults_to_one():
    memo = _validate(_memo(works="GRANARY@0,0"))
    assert [w.priority for w in memo.proposed_works] == [1]
    assert any(
        w.startswith("MISSING_SEGMENT:PROPOSED_WORKS:priority")
        for w in memo.normalization_warnings
    )


def test_works_unknown_facility_drops_only_that_item():
    memo = _validate(_memo(works="AQUEDUCT@0,0#1 | ROAD@1,1#1"))
    assert [w.facility for w in memo.proposed_works] == [FacilityKind.ROAD]
    assert "UNKNOWN_FACILITY:PROPOSED_WORKS:AQUEDUCT" in memo.normalization_warnings


def test_works_garbage_line_degrades_to_none():
    memo = _validate(_memo(works="请陆续修缮北境堡垒"))
    assert memo.proposed_works == []
    assert "DEGRADED_TO_NONE:PROPOSED_WORKS" in memo.normalization_warnings


def test_works_none_is_not_a_degradation():
    memo = _validate(_memo(works="NONE"))
    assert memo.proposed_works == []
    assert memo.normalization_warnings == []


# --------------------------------------------------------------- BUDGET_REQUEST
def test_interior_budget_request_has_two_gold_segments():
    memo = _validate(_memo(budget="gold_works=120 | gold_research=30"))
    assert memo.budget_request_gold_works == 120.0
    assert memo.budget_request_gold_research == 30.0


def test_interior_budget_request_negative_is_zeroed():
    memo = _validate(_memo(budget="gold_works=-40 | gold_research=0"))
    assert memo.budget_request_gold_works == 0.0
    assert "CLAMPED:BUDGET_REQUEST.gold_works:-40.0->0.0" in memo.normalization_warnings


def test_interior_budget_request_missing_segment_defaults_to_zero():
    memo = _validate(_memo(budget="gold_works=80"))
    assert memo.budget_request_gold_works == 80.0
    assert memo.budget_request_gold_research == 0.0
    assert (
        "MISSING_SEGMENT:BUDGET_REQUEST.gold_research" in memo.normalization_warnings
    )


def test_interior_budget_request_none_line_is_zero():
    memo = _validate(_memo(budget="NONE"))
    assert memo.budget_request_gold_works == 0.0
    assert memo.budget_request_gold_research == 0.0


# --------------------------------------------------------------- RESEARCH_FOCUS
def test_research_focus_known_tech_and_share():
    memo = _validate(_memo(research="tech=IRON_WORKING | share=0.40"))
    assert memo.research_focus_tech == "IRON_WORKING"
    assert memo.research_focus_share == 0.40


def test_research_focus_share_is_clamped():
    memo = _validate(_memo(research="tech=IRON_WORKING | share=1.80"))
    assert memo.research_focus_share == 1.0
    assert any(
        w.startswith("CLAMPED:RESEARCH_FOCUS.share")
        for w in memo.normalization_warnings
    )


def test_research_focus_unknown_tech_falls_back_to_none():
    memo = _validate(_memo(research="tech=GUNPOWDER | share=0.50"))
    assert memo.research_focus_tech == ""
    assert memo.research_focus_share == 0.0
    assert "UNKNOWN_TECH:RESEARCH_FOCUS:GUNPOWDER" in memo.normalization_warnings
    assert "ZEROED:RESEARCH_FOCUS.share:0.5->0.0" in memo.normalization_warnings


def test_research_focus_without_whitelist_reports_unavailable_fact():
    # D-165：本局还没有「可研清单」这个事实源时，宁可落 NONE，不放未校验的 ID 下传。
    memo = _validate(
        _memo(research="tech=IRON_WORKING | share=0.20"), techs=frozenset()
    )
    assert memo.research_focus_tech == ""
    assert "UNAVAILABLE_FACT:RESEARCH_FOCUS.tech" in memo.normalization_warnings


def test_research_focus_none_with_share_is_zeroed():
    memo = _validate(_memo(research="tech=NONE | share=0.60"))
    assert memo.research_focus_tech == ""
    assert memo.research_focus_share == 0.0
    assert "ZEROED:RESEARCH_FOCUS.share:0.6->0.0" in memo.normalization_warnings


# ------------------------------------------------------------------------ 兼容门
def test_civ_disabled_ignores_the_three_lines_without_warnings():
    memo = _validate(
        _memo(
            budget="gold_works=100 | gold_research=50",
            works="GRANARY@0,0#2",
            research="tech=IRON_WORKING | share=0.40",
        ),
        civ_enabled=False,
    )
    assert memo.proposed_works == []
    assert memo.budget_request_gold_works == 0.0
    assert memo.budget_request_gold_research == 0.0
    assert memo.research_focus_tech == ""
    assert memo.research_focus_share == 0.0
    assert memo.normalization_warnings == []


def test_civ_enabled_missing_three_lines_only_warns_optional():
    text = "<MEMO>\n" + "\n".join(_HEAD + _TAIL) + "\n</MEMO>"
    memo = _validate(text)
    assert memo.normalization_warnings == [
        "MISSING_OPTIONAL:BUDGET_REQUEST",
        "MISSING_OPTIONAL:PROPOSED_WORKS",
        "MISSING_OPTIONAL:RESEARCH_FOCUS",
    ]
