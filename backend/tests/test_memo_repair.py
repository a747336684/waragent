"""大臣奏报的一次定向修复与称病降级测试（施工文档 §5.3 / §16.1）。

重点：最多修一次、失败不造假、夹回警告不触发修复、
修复提示不得搬运提示词正文。
"""
from dataclasses import dataclass

from app.agents.memo_validator import MemoContext
from app.agents.minister_repair import (
    MINISTER_REPAIR_MAX_ATTEMPTS,
    SeatResult,
    build_memo_repair_prompt,
    finalize_minister_memo,
)
from app.domain.court import CourtSeat, SeatOutcome
from app.domain.enums import AgentCallStatus
from app.domain.events import AgentCall

GOOD_WAR_MEMO = """<MEMO>
SEAT: WAR_MINISTER
STANCE: 北线可破
ASSESSMENT: 敌军工事薄弱
PROPOSED_ACTION_1: ASSAULT
TARGET_1: R_NORTH
PARAMETERS_1: commitment=0.45
BUDGET_REQUEST: gold=1600 | manpower=3000
URGENCY: 4
RISK_IF_IGNORED: 错过窗口
TO_MONARCH: 请准北伐
</MEMO>"""

OVER_URGENCY_MEMO = GOOD_WAR_MEMO.replace("URGENCY: 4", "URGENCY: 9")

NO_BLOCK_TEXT = "\u81e3\u4ee5\u4e3a\u5317\u7ebf\u53ef\u7834\uff0c\u4f46\u5fd8\u4e86\u683c\u5f0f\u3002"


def _context() -> MemoContext:
    return MemoContext(
        seat=CourtSeat.WAR_MINISTER,
        legal_military_actions={
            "ASSAULT": ("R_NORTH",),
            "PROBE": ("R_NORTH",),
        },
        known_country_ids=frozenset({"C_B"}),
        commitment_ranges={"ASSAULT": (0.20, 0.60), "PROBE": (0.10, 0.25)},
        stock_gold=5000,
        stock_manpower=8000,
        stock_food=4000,
    )


def _call() -> AgentCall:
    return AgentCall.stub_template(
        simulation_id="SIM1", turn=3, country_id="C_A"
    )


@dataclass
class _FakeResult:
    text: str
    prompt_tokens: int = 11
    completion_tokens: int = 22


class _FakeGateway:
    """只记录调用次数并回放预设文本的测试替身。"""

    def __init__(self, reply: str):
        self.reply = reply
        self.calls: list[dict] = []

    def call(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeResult(text=self.reply)


class _BoomGateway:
    """传输层直接爆的替身。"""

    def __init__(self):
        self.calls = 0

    def call(self, **kwargs):
        self.calls += 1
        raise RuntimeError("socket hung up")


def test_repair_budget_is_one():
    assert MINISTER_REPAIR_MAX_ATTEMPTS == 1


def test_happy_path_completed_without_gateway():
    call = _call()
    res = finalize_minister_memo(
        raw_text=GOOD_WAR_MEMO,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=call,
    )
    assert isinstance(res, SeatResult)
    assert res.outcome is SeatOutcome.COMPLETED
    assert res.memo is not None
    assert res.reason == ""
    assert call.status is AgentCallStatus.COMPLETED
    assert call.seat is CourtSeat.WAR_MINISTER
    assert call.seat_outcome is SeatOutcome.COMPLETED
    assert call.repair_used is False
    assert call.parsed_payload != {}
    assert call.raw_response == GOOD_WAR_MEMO


def test_clamped_value_does_not_trigger_repair():
    """D-22b：夹回是已处理的降级痕迹，不是结构失败。"""
    gw = _FakeGateway(GOOD_WAR_MEMO)
    call = _call()
    res = finalize_minister_memo(
        raw_text=OVER_URGENCY_MEMO,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=call,
        gateway=gw,
    )
    assert res.outcome is SeatOutcome.COMPLETED
    assert gw.calls == []
    assert res.memo is not None
    assert res.memo.urgency == 5
    assert any(w.startswith("CLAMPED:URGENCY") for w in res.memo.normalization_warnings)


def test_no_block_without_gateway_is_sick():
    call = _call()
    res = finalize_minister_memo(
        raw_text=NO_BLOCK_TEXT,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=call,
    )
    assert res.outcome is SeatOutcome.SICK
    assert res.memo is None
    assert res.reason
    assert call.status is AgentCallStatus.DEGRADED
    assert call.seat_outcome is SeatOutcome.SICK
    assert call.repair_used is False
    assert call.validation_code == "NO_MEMO_BLOCK"
    assert call.parse_errors


def test_repair_succeeds_marks_repaired():
    gw = _FakeGateway(GOOD_WAR_MEMO)
    call = _call()
    res = finalize_minister_memo(
        raw_text=NO_BLOCK_TEXT,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=call,
        gateway=gw,
    )
    assert res.outcome is SeatOutcome.REPAIRED
    assert res.memo is not None
    assert res.failure_first is not None
    assert res.failure_second is None
    assert call.status is AgentCallStatus.COMPLETED
    assert call.seat_outcome is SeatOutcome.REPAIRED
    assert call.repair_used is True
    assert call.repair_prompt
    assert call.raw_response_repair == GOOD_WAR_MEMO
    assert len(gw.calls) == MINISTER_REPAIR_MAX_ATTEMPTS


def test_repair_accumulates_tokens():
    gw = _FakeGateway(GOOD_WAR_MEMO)
    call = _call()
    before_prompt = call.prompt_tokens
    before_completion = call.completion_tokens
    finalize_minister_memo(
        raw_text=NO_BLOCK_TEXT,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=call,
        gateway=gw,
    )
    assert call.prompt_tokens == before_prompt + 11
    assert call.completion_tokens == before_completion + 22


def test_repair_still_bad_is_sick_and_only_tried_once():
    gw = _FakeGateway("\u8fd8\u662f\u6ca1\u6709\u5757")
    call = _call()
    res = finalize_minister_memo(
        raw_text=NO_BLOCK_TEXT,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=call,
        gateway=gw,
    )
    assert res.outcome is SeatOutcome.SICK
    assert res.memo is None
    assert res.failure_first is not None
    assert res.failure_second is not None
    assert len(gw.calls) == 1
    assert call.status is AgentCallStatus.DEGRADED
    assert len(call.parse_errors) >= 2


def test_repair_transport_error_is_sick():
    gw = _BoomGateway()
    call = _call()
    res = finalize_minister_memo(
        raw_text=NO_BLOCK_TEXT,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=call,
        gateway=gw,
    )
    assert res.outcome is SeatOutcome.SICK
    assert gw.calls == 1
    assert any(e.startswith("REPAIR_TRANSPORT:") for e in call.parse_errors)
    assert call.status is AgentCallStatus.DEGRADED


def test_repair_uses_repair_role():
    gw = _FakeGateway(GOOD_WAR_MEMO)
    finalize_minister_memo(
        raw_text=NO_BLOCK_TEXT,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=_call(),
        gateway=gw,
    )
    assert gw.calls[0]["role"] == "repair"
    assert gw.calls[0]["country_id"] == "C_A"


def test_missing_required_field_reports_field_names():
    text = "<MEMO>\nSEAT: WAR_MINISTER\nURGENCY: 3\n</MEMO>"
    call = _call()
    res = finalize_minister_memo(
        raw_text=text,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=call,
    )
    assert res.outcome is SeatOutcome.SICK
    assert res.failure_first is not None
    assert "PROPOSED_ACTION_1" in res.failure_first.fields
    assert call.validation_code == "MISSING_FIELD"


def test_repair_prompt_repeats_complete_exact_contract_but_no_prompt_body():
    call = _call()
    res = finalize_minister_memo(
        raw_text=NO_BLOCK_TEXT,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=call,
    )
    prompt = build_memo_repair_prompt(
        res.failure_first, seat=CourtSeat.WAR_MINISTER, original_raw=NO_BLOCK_TEXT
    )
    assert "<MEMO>" in prompt
    assert "SEAT: WAR_MINISTER" in prompt
    assert "PROPOSED_ACTION_1" in prompt
    assert "PROPOSED_ACTION_2" in prompt
    assert "PROPOSED_ACTION_3" in prompt
    assert "PARAMETERS_1: commitment=<数值或 NONE>" in prompt
    assert "BUDGET_REQUEST" in prompt
    assert "BUDGET_REQUEST: gold=<数值> | manpower=AUTO" in prompt
    assert prompt.index("SEAT: WAR_MINISTER") < prompt.index("STANCE:")
    assert prompt.index("STANCE:") < prompt.index("PROPOSED_ACTION_1:")
    assert prompt.index("PROPOSED_ACTION_1:") < prompt.index("BUDGET_REQUEST:")
    # 不得搬运提示词正文、人格、阈值与战略建议（§16.3）。
    for banned in (
        "\u4e7e\u7eb2",
        "\u4f60\u662f",
        "\u6267\u5ff5",
        "0.60",
        "\u5efa\u8bae\u4f60",
    ):
        assert banned not in prompt


def test_repair_prompt_always_refixes_seat_after_malformed_composite_field():
    """回归 2026-08-08：修 BUDGET_REQUEST 时不能把英文 SEAT 二次改坏。"""
    malformed = GOOD_WAR_MEMO.replace(
        "BUDGET_REQUEST: gold=1600 | manpower=3000",
        "BUDGET_REQUEST: 金=1600 | 兵=3000",
    )
    result = finalize_minister_memo(
        raw_text=malformed,
        seat=CourtSeat.WAR_MINISTER,
        context=_context(),
        agent_call=_call(),
    )
    assert result.failure_first is not None
    assert result.failure_first.issue.value == "MALFORMED_FIELD"
    prompt = build_memo_repair_prompt(
        result.failure_first,
        seat=CourtSeat.WAR_MINISTER,
        original_raw=malformed,
    )
    assert "无论上一条错在哪里，SEAT 必须原样写成：SEAT: WAR_MINISTER" in prompt
    assert "BUDGET_REQUEST: gold=<数值> | manpower=AUTO" in prompt


def test_monarch_seat_rejected():
    raised = False
    try:
        finalize_minister_memo(
            raw_text=GOOD_WAR_MEMO,
            seat=CourtSeat.MONARCH,
            context=_context(),
            agent_call=_call(),
        )
    except ValueError:
        raised = True
    assert raised


def test_context_seat_mismatch_rejected():
    raised = False
    try:
        finalize_minister_memo(
            raw_text=GOOD_WAR_MEMO,
            seat=CourtSeat.FINANCE_MINISTER,
            context=_context(),
            agent_call=_call(),
        )
    except ValueError:
        raised = True
    assert raised
