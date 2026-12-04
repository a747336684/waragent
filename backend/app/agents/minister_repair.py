"""大臣奏报的一次定向修复与称病降级（施工文档 §5.3）。

控制流完全对齐旧的 :func:`app.agents.repair.finalize_country_decision`，
只是终点不同：旧链路失败降为 HOLD，本链路失败判 ``SICK``。

1. parse + validate → 成功即返回 ``outcome=COMPLETED``
2. 首次失败 + 有 gateway → 只含**字段名与结构规则**的修复提示 → LLM 一次
   → 再 parse + validate → 成功 ``REPAIRED``；仍失败 ``SICK``
3. 首次失败 + 无 gateway → 直接 ``SICK``

硬约束：

- 一回合内每席至多进入一次 ``REPAIRING``（:data:`MINISTER_REPAIR_MAX_ATTEMPTS`）。
- **修复提示不得含提示词正文、公式、阈值或战略建议**（§16.3 验收项）；
  本模块只告诉模型「哪一行不合格、应该长什么样」。
- **失败不造假**（§2.5 / §5.3 第 6 条）：``SICK`` 时 ``memo=None``，
  绝不生成虚构奏报。
- 夹回与截断（``normalization_warnings``）**不触发修复**：它们是已经处理完的
  降级痕迹，不是结构性失败（D-22b）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.agents.llm_gateway import LLM_ROLE_REPAIR, LlmGateway
from app.agents.memo_parser import MEMO_FIELDS_BY_SEAT, NoMemoBlock, parse
from app.agents.memo_prompt_contract import memo_block_template
from app.agents.memo_validator import (
    REQUIRED_MEMO_FIELDS,
    MemoContext,
    MemoIssue,
    MemoValidationFailure,
    validate_memo,
)
from app.agents.prompt_guardrails import INSTRUCTION_PRIORITY_BLOCK
from app.domain.court import CourtSeat, SeatOutcome
from app.domain.court_memos import CourtMemo
from app.domain.enums import AgentCallStatus
from app.domain.events import AgentCall

# 施工文档 §5.3：最多一次定向修复。与旧链路一致，不得提高。
MINISTER_REPAIR_MAX_ATTEMPTS: int = 1

# 修复轮只重写一个 <MEMO> 块，比旧链路的 14 行决策短，700 token 足够。
MINISTER_REPAIR_MAX_TOKENS: int = 700

MINISTER_REPAIR_GUIDE: str = (
    "\u4f60\u4e0a\u4e00\u6761\u56de\u590d\u7684\u683c\u5f0f\u4e0d\u5408\u683c\uff0c\u73b0\u5728\u53ea\u4fee\u683c\u5f0f\uff0c\u4e0d\u6539\u4e3b\u5f20\u3002\n"
    "\u89c4\u5219\uff1a\n"
    "1. \u53ea\u8f93\u51fa\u4e00\u4e2a\u5b8c\u6574\u7684 <MEMO> \u5757\uff0c\u5757\u5916\u4e0d\u5f97\u6709\u4efb\u4f55\u6587\u5b57\u3002\n"
    "2. \u6bcf\u884c\u5199\u6210\u300c\u5b57\u6bb5\u540d: \u503c\u300d\uff0c\u5b57\u6bb5\u540d\u5168\u5927\u5199\uff0c\u4e0d\u5f97\u6539\u540d\u3001\u4e0d\u5f97\u7ffb\u8bd1\u3002\n"
    "3. \u591a\u6bb5\u5b57\u6bb5\u7528\u534a\u89d2\u7ad6\u7ebf | \u5206\u9694\uff0c\u6bb5\u5185\u5199\u6210\u300ckey=\u503c\u300d\u3002\n"
    "4. \u6ca1\u6709\u5185\u5bb9\u7684\u5b57\u6bb5\u5199 NONE\uff0c\u4e0d\u8981\u6574\u884c\u5220\u6389\u3002\n"
    "5. \u4e0d\u8981\u8f93\u51fa\u89e3\u91ca\u3001\u9053\u6b49\u6216\u601d\u8003\u8fc7\u7a0b\u3002\n"
)

# 按问题分类给一句只说结构的提示。不出现阈值、公式、候选动作表或战略建议。
_REPAIR_HINTS: dict[MemoIssue, str] = {
    MemoIssue.NO_MEMO_BLOCK: (
        "\u4f60\u7684\u56de\u590d\u91cc\u627e\u4e0d\u5230 <MEMO> \u5757\u3002\u8bf7\u91cd\u65b0\u8f93\u51fa\uff0c"
        "\u4ee5 <MEMO> \u5f00\u5934\uff0c\u4ee5 </MEMO> \u7ed3\u5c3e\u3002"
    ),
    MemoIssue.SEAT_MISMATCH: (
        "SEAT \u884c\u5199\u9519\u4e86\u3002\u5b83\u5fc5\u987b\u6070\u597d\u662f\uff1aSEAT: {seat}"
    ),
    MemoIssue.MISSING_FIELD: (
        "\u7f3a\u4e86\u5fc5\u586b\u884c\uff1a{fields}\u3002\u8bf7\u628a\u5b83\u4eec\u8865\u9f50\u540e"
        "\u91cd\u65b0\u8f93\u51fa\u6574\u4e2a\u5757\u3002"
    ),
    MemoIssue.MALFORMED_FIELD: (
        "\u8fd9\u4e00\u884c\u7684\u683c\u5f0f\u4e0d\u5408\u683c\uff1a{fields}\u3002\u8bf7\u6309\u6a21\u677f"
        "\u91cd\u5199\u8be5\u884c\uff0c\u5176\u4f59\u884c\u4fdd\u6301\u4e0d\u53d8\u3002"
    ),
}


@dataclass(frozen=True)
class SeatResult:
    """一席大臣本回合的最终结果（施工文档 §5.3 第 6 条）。

    Attributes:
        seat: 席位。
        memo: 分型成功的奏报；``outcome=SICK`` 时恒为 ``None``（不造假）。
        outcome: 四态之一（``COMPLETED`` / ``REPAIRED`` / ``SICK`` / ``DEGRADED``）。
        reason: 人可读原因，成功时为空串。写进朝议纪要。
        agent_call: 已回填状态与痕迹的调用记录。
        failure_first: 首轮失败（若有）。
        failure_second: 修复轮失败（若有）。
    """

    seat: CourtSeat
    memo: Optional[CourtMemo]
    outcome: SeatOutcome
    reason: str
    agent_call: AgentCall
    failure_first: Optional[MemoValidationFailure] = None
    failure_second: Optional[MemoValidationFailure] = None


def build_memo_repair_prompt(
    failure: MemoValidationFailure, *, seat: CourtSeat, original_raw: str
) -> str:
    """构造只含字段名与结构规则的修复提示（施工文档 §5.3 / §16.3）。

    提示里**不出现**任何提示词正文、人格、仪表盘数值、公式与阈值，
    只出现字段名与“一行一字段”这类结构要求。

    Args:
        failure: 首轮失败。
        seat: 期待席位。
        original_raw: 模型首轮原文，原样回贴供其定位。

    Returns:
        可直接作为 ``user`` 文本发送的修复提示。
    """
    hint_template = _REPAIR_HINTS.get(failure.issue, _REPAIR_HINTS[MemoIssue.MALFORMED_FIELD])
    hint = hint_template.format(
        seat=seat.value, fields=", ".join(failure.fields) or "(\u672a\u77e5)"
    )
    ordered_fields = ", ".join(MEMO_FIELDS_BY_SEAT[seat])
    template = memo_block_template(seat)
    return (
        INSTRUCTION_PRIORITY_BLOCK
        + "\n\n"
        + MINISTER_REPAIR_GUIDE
        + "\n"
        + hint
        + "\n\n"
        + f"无论上一条错在哪里，SEAT 必须原样写成：SEAT: {seat.value}\n"
        + "下面是本席完整逐字模板。字段名、字段顺序、固定英文值与 key= 形状都要照抄；"
        + "只替换尖括号里的内容：\n"
        + template
        + "\n\n"
        + f"本席完整字段顺序：{ordered_fields}\n\n"
        + "\u4f60\u4e0a\u4e00\u6761\u7684\u539f\u6587\uff1a\n"
        + (original_raw or "")[:1200]
        + "\n\n\u8bf7\u91cd\u65b0\u8f93\u51fa\u4e00\u4e2a\u5408\u683c\u7684 <MEMO> \u5757\u3002"
    )


def _try_parse_validate(
    raw_text: str, *, seat: CourtSeat, context: MemoContext
) -> tuple[Optional[CourtMemo], Optional[MemoValidationFailure]]:
    """解析 + 分型一次，把两类异常收敛为同一种失败对象。

    Args:
        raw_text: 模型原文。
        seat: 期待席位。
        context: 本席可见的事实边界。

    Returns:
        ``(memo, failure)``；成功时 ``failure is None``。
    """
    try:
        parsed = parse(raw_text)
    except NoMemoBlock as exc:
        return None, MemoValidationFailure(
            MemoIssue.NO_MEMO_BLOCK, seat=seat, fields=(), detail=str(exc)
        )
    try:
        return validate_memo(parsed, context=context), None
    except MemoValidationFailure as exc:
        return None, exc


def _sick(
    *,
    seat: CourtSeat,
    agent_call: AgentCall,
    reason: str,
    failure_first: Optional[MemoValidationFailure],
    failure_second: Optional[MemoValidationFailure] = None,
) -> SeatResult:
    """把一席判为称病并回填调用记录。

    ``AgentCallStatus`` 没有 ``SICK`` 成员（§2.2 不变式：旧枚举不改），
    因此传输层状态记 ``DEGRADED``，席位级结果记 ``SeatOutcome.SICK``。详见 D-22。

    Args:
        seat: 席位。
        agent_call: 调用记录，就地修改。
        reason: 人可读原因。
        failure_first: 首轮失败。
        failure_second: 修复轮失败。

    Returns:
        ``outcome=SICK`` 且 ``memo=None`` 的 :class:`SeatResult`。
    """
    agent_call.status = AgentCallStatus.DEGRADED
    agent_call.seat_outcome = SeatOutcome.SICK
    return SeatResult(
        seat=seat,
        memo=None,
        outcome=SeatOutcome.SICK,
        reason=reason,
        agent_call=agent_call,
        failure_first=failure_first,
        failure_second=failure_second,
    )


def finalize_minister_memo(
    *,
    raw_text: str,
    seat: CourtSeat,
    context: MemoContext,
    agent_call: AgentCall,
    gateway: Optional[LlmGateway] = None,
    repair_temperature: float = 0.1,
    repair_max_tokens: int = MINISTER_REPAIR_MAX_TOKENS,
) -> SeatResult:
    """把一席大臣的首轮原文转为冻结奏报；最多修复一次；失败判称病。

    Args:
        raw_text: 模型首轮原文。
        seat: 期待席位；必须是四臣之一。
        context: 本席可见的事实边界，``context.seat`` 必须与 ``seat`` 一致。
        agent_call: 本次调用的记录，就地回填状态、痕迹与 ``parsed_payload``。
        gateway: LLM 网关；为 ``None`` 时不修复，首轮失败即称病。
        repair_temperature: 修复轮温度。
        repair_max_tokens: 修复轮最大输出 token。

    Returns:
        :class:`SeatResult`。

    Raises:
        ValueError: ``seat`` 不是四臣之一，或 ``context.seat`` 与 ``seat`` 不一致。
    """
    if seat not in REQUIRED_MEMO_FIELDS:
        raise ValueError(
            f"finalize_minister_memo \u53ea\u5904\u7406\u56db\u81e3\uff0c\u4e0d\u5904\u7406 {seat.value}"
        )
    if context.seat is not seat:
        raise ValueError(
            f"context.seat={context.seat.value} \u4e0e seat={seat.value} \u4e0d\u4e00\u81f4"
        )

    agent_call.seat = seat
    agent_call.raw_response = raw_text or ""

    memo, failure_first = _try_parse_validate(raw_text, seat=seat, context=context)
    if memo is not None and failure_first is None:
        agent_call.status = AgentCallStatus.COMPLETED
        agent_call.seat_outcome = SeatOutcome.COMPLETED
        agent_call.parsed_payload = memo.model_dump(mode="json")
        return SeatResult(
            seat=seat,
            memo=memo,
            outcome=SeatOutcome.COMPLETED,
            reason="",
            agent_call=agent_call,
        )

    assert failure_first is not None  # 上一分支已穷尽成功情形
    agent_call.parse_errors.append(
        f"{failure_first.issue.value}: {failure_first.detail[:120]}"
    )
    agent_call.validation_code = failure_first.issue.value
    if failure_first.fields:
        agent_call.parse_errors.append(
            f"FIELDS[{failure_first.issue.value}]: {', '.join(failure_first.fields)}"
        )

    if gateway is None:
        return _sick(
            seat=seat,
            agent_call=agent_call,
            reason=f"{failure_first.issue.value}\uff0c\u65e0\u7f51\u5173\u53ef\u4fee\u590d",
            failure_first=failure_first,
        )

    agent_call.status = AgentCallStatus.REPAIRING
    agent_call.repair_used = True
    repair_user = build_memo_repair_prompt(
        failure_first, seat=seat, original_raw=raw_text or ""
    )
    try:
        result = gateway.call(
            role=LLM_ROLE_REPAIR,
            system="",
            user=repair_user,
            country_id=agent_call.country_id,
            temperature=repair_temperature,
            max_tokens=repair_max_tokens,
        )
    except Exception as exc:
        agent_call.parse_errors.append(f"REPAIR_TRANSPORT: {type(exc).__name__}: {exc}")
        return _sick(
            seat=seat,
            agent_call=agent_call,
            reason=f"\u4fee\u590d\u8f6e\u4f20\u8f93\u5931\u8d25: {type(exc).__name__}",
            failure_first=failure_first,
        )

    agent_call.completion_tokens += int(getattr(result, "completion_tokens", 0) or 0)
    agent_call.prompt_tokens += int(getattr(result, "prompt_tokens", 0) or 0)
    agent_call.repair_prompt = repair_user
    agent_call.raw_response_repair = result.text or ""

    memo2, failure_second = _try_parse_validate(
        result.text, seat=seat, context=context
    )
    if memo2 is not None and failure_second is None:
        agent_call.status = AgentCallStatus.COMPLETED
        agent_call.seat_outcome = SeatOutcome.REPAIRED
        agent_call.parsed_payload = memo2.model_dump(mode="json")
        return SeatResult(
            seat=seat,
            memo=memo2,
            outcome=SeatOutcome.REPAIRED,
            reason="",
            agent_call=agent_call,
            failure_first=failure_first,
        )

    assert failure_second is not None
    agent_call.parse_errors.append(
        f"{failure_second.issue.value}: {failure_second.detail[:120]}"
    )
    return _sick(
        seat=seat,
        agent_call=agent_call,
        reason=f"\u4fee\u590d\u540e\u4ecd\u4e0d\u5408\u683c: {failure_second.issue.value}",
        failure_first=failure_first,
        failure_second=failure_second,
    )


__all__ = [
    "MINISTER_REPAIR_GUIDE",
    "MINISTER_REPAIR_MAX_ATTEMPTS",
    "MINISTER_REPAIR_MAX_TOKENS",
    "SeatResult",
    "build_memo_repair_prompt",
    "finalize_minister_memo",
]
