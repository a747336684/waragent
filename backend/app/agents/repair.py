"""一次定向修复 + HOLD 降级编排（施工步骤 5 / §3.5 / §6 / §11.27）。

进入本模块的 raw_text 已经是 LLM 的首轮回复。内部流程：
1. parse+validate → 成功即返回 (TurnCommandSet, AgentCall[status=COMPLETED])
2. 首次失败 + 有 gateway：构造只含错误码与合法值的修复提示 → LLM 一次
   → 再 parse+validate → 成功则 COMPLETED；仍失败 → HOLD 降级 + DEGRADED
3. 首次失败 + 无 gateway：直接 HOLD 降级 + DEGRADED

硬约束：一个回合内 REPAIRING 至多进入一次；修复提示不得含公式/阈值/战略建议。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.agents.action_validator import (
    ValidationCode,
    ValidationFailure,
    hold_downgrade,
    validate,
)
from app.agents.court_ruling_normalizer import (
    WARN_HOLD_DOWNGRADED,
    has_ruling_metadata,
    normalize_court_ruling,
)
from app.agents.llm_gateway import LLM_ROLE_REPAIR, LlmGateway
from app.agents.prompt_builder import _OUTPUT_PROTOCOL
from app.agents.prompt_guardrails import INSTRUCTION_PRIORITY_BLOCK
from app.agents.response_parser import NoDecisionBlock, ParsedDecision, parse
from app.domain.commands import TurnCommandSet
from app.domain.enums import AgentCallStatus
from app.domain.events import AgentCall
from app.domain.world import WorldState

REPAIR_PROMPT_TEMPLATES: dict = {
    ValidationCode.NO_DECISION_BLOCK: "你上一条回复缺少 <DECISION> 块。请只输出完整的 <DECISION> 块。",
    ValidationCode.MISSING_FIELD: "缺少字段：{legal}。请补全后重新输出整个块。",
    ValidationCode.UNKNOWN_ACTION: "{orig} 不是合法动作。只能从以下选择：{legal}",
    ValidationCode.TARGET_NOT_FOUND: "{orig} 不是可用目标。可用目标：{legal}",
    ValidationCode.TARGET_TYPE_MISMATCH: "{orig} 类型错误。可用：{legal}",
    ValidationCode.TARGET_NOT_ADJACENT: "{orig} 不与你控制的地区相邻。可选目标：{legal}",
    ValidationCode.TARGET_NOT_AT_WAR: "你与目标所属国家并未交战。当前交战国：{legal}",
    ValidationCode.TARGET_NOT_FORTIFIABLE: "{orig} 无法继续修建工事。可选：{legal}",
    ValidationCode.COMMITMENT_OUT_OF_RANGE: "commitment 必须在 {legal} 之间。",
    ValidationCode.ACTION_NOT_AVAILABLE: "{orig} 当前不可用。可用动作：{legal}",
    ValidationCode.INSUFFICIENT_RESOURCES: "资源不足以执行 {orig}。请换一个动作。",
    ValidationCode.TOO_MANY_DIPLOMATIC_ACTIONS: "每回合最多两个外交动作（DECLARE_WAR 不占用这两个名额，可额外携带）。请只保留最重要的两个。",
    ValidationCode.DUPLICATE_PROPOSAL: "该提议已结束。待响应的提议：{legal}",
    ValidationCode.WAR_GOAL_INVALID: "宣战必须包含理由与 1~2 个战争目标。可选类型：{legal}",
    ValidationCode.PEACE_TERMS_EXCEED_GOALS: "和平条款超出已声明目标过多。可索要：{legal}",
    ValidationCode.MESSAGE_TOO_LONG: "{orig} 超过 {legal} 字。请缩短。",
}

REPAIR_SYSTEM_PROMPT = (
    "你是负责修复上一条决策输出的助手。"
    "只输出一个完整的 <DECISION> 块，字段顺序与格式必须符合 OUTPUT_PROTOCOL；"
    "不要输出解释、不要计算或声明战果、不要重新规划战略。"
)


def _repair_context_block(world: WorldState, country_id: str) -> str:
    """v1.37：修复轮的事实上下文——合法动作表（含各格归属）+ 缩略地图。

    修复轮此前只能看到错误码和自己的原文，看到“可用目标：1,-1, 1,-2”
    也不知道那是哪里、是谁的，于是第二轮常常填 TARGET=None 再错一次直接降级。
    上下文缺失远好于整国 HOLD，因此任何异常都必须吃掉。
    """
    try:
        from app.agents.prompt_builder import _render_legal_actions
        from app.agents.state_compiler import _build_mini_map, build_legal_actions

        parts = [_render_legal_actions(build_legal_actions(country_id, world))]
        mini = _build_mini_map(world)
        if mini:
            parts.append(mini)
        return "\n\n".join(parts)
    except Exception:  # pragma: no cover - 上下文缺失不应阻断修复
        return ""


def build_repair_prompt(
    failure: ValidationFailure,
    original_raw: str = "",
    context_block: str = "",
) -> str:
    template = REPAIR_PROMPT_TEMPLATES.get(failure.code)
    if template is None:
        template = "错误 {code}。合法值：{legal}。原始意图：{orig}"
    legal = ", ".join(str(v) for v in failure.legal_values)
    body = template.format(
        code=failure.code.value,
        legal=legal or "（无）",
        orig=failure.original_intent or "（未提供）",
    )
    # 关键修复：兼容接口不支持 system 且每次调用无状态，修复模型既看不到自己
    # 上一条写了什么，也不知道输出格式。必须把 OUTPUT_PROTOCOL 与上一条原文
    # 一并回传，否则模型只会反问“请提供原文/协议”，导致 NO_DECISION_BLOCK 降级。
    original_block = (original_raw or "").strip() or "（上一条回复未能解析出 <DECISION> 块）"
    # v1.37：把合法动作表 + 缩略地图一并回传（没有则为空字串）。
    context = f"{context_block.strip()}\n\n" if (context_block or "").strip() else ""
    return (
        f"{INSTRUCTION_PRIORITY_BLOCK}\n\n"
        "你上一条决策输出未通过校验。请在保持整体战略不变的前提下，只修正被指出的"
        "问题，并重新输出一个完整、合法的 <DECISION> 块。\n\n"
        f"{_OUTPUT_PROTOCOL}\n\n"
        f"{context}"
        "[你上一条的原始输出]\n"
        f"{original_block}\n\n"
        "[本次需要修复的问题]\n"
        f"错误码：{failure.code.value}\n"
        f"具体说明：{body}\n\n"
        "修复要求：\n"
        "1. 保留上一条中所有合法的字段与战略意图，只改动与上述错误相关的部分。\n"
        "2. 按 OUTPUT_PROTOCOL 里列出的字段顺序逐行完整输出（从 ASSESSMENT 到 "
        "PUBLIC_MESSAGE，一个字段一行，不要省略任何一行），块外不得有任何文字。\n"
        "3. 坐标一律连括号写，例如 TARGET_1: (-2,1)；只能从上面 [LEGAL_ACTIONS] 或"
        "「可用目标」里原样挑一个，不要自己编造，也不要填 NONE 逃避。\n"
        "4. 不要解释、不要道歉、不要提问，直接输出修好的 <DECISION> 块。"
    )


def _ruling_source(*candidates: Optional[ParsedDecision]) -> Optional[ParsedDecision]:
    """按优先级挑一份带裁断元数据的解析结果。

    Args:
        *candidates: 候选解析结果，靠前的优先；允许含 None。

    Returns:
        第一份带三行裁断字段的结果；都没带则 None。
    """
    for parsed in candidates:
        if has_ruling_metadata(parsed):
            return parsed
    return None


def _ruling_preservation_clause(parsed: Optional[ParsedDecision]) -> str:
    """首轮带了裁断字段时，提醒修复轮原样带回来。

    Args:
        parsed: 首轮解析结果。

    Returns:
        需要追加的第 5 条修复要求；不需要时为空串。
    """
    if not has_ruling_metadata(parsed):
        return ""
    ordered = (
        "WAR_MINISTER",
        "FINANCE_MINISTER",
        "FOREIGN_MINISTER",
        "INTERIOR_MINISTER",
        "ADOPTED_FROM",
        "REJECTED",
        "RULING_REASON",
    )
    present = [name for name in ordered if name in parsed.fields_present]
    return (
        "\n5. 上一条末尾的裁断字段（"
        + " / ".join(present)
        + "）必须原样保留在 PUBLIC_MESSAGE 之后，内容不要改动。"
    )


def _attach_ruling(
    command: TurnCommandSet,
    *candidates: Optional[ParsedDecision],
    agent_call: AgentCall,
    hold_downgraded: bool,
) -> TurnCommandSet:
    """§5.5 旁路：旧 16 个错误码判完之后，才归一裁断并挂到命令上。

    Args:
        command: 已通过校验（或已降级为 HOLD）的冻结命令。
        *candidates: 候选解析结果，靠前的优先。
        agent_call: 就地回填 parsed_payload，供纪要与诊断页取用。
        hold_downgraded: 是否走了 HOLD 兜底，是则补一条 HOLD_DOWNGRADED 痕迹。

    Returns:
        附好 court_ruling 的命令；没有裁断元数据时原样返回。
    """
    parsed = _ruling_source(*candidates)
    if parsed is None:
        return command
    extra = (WARN_HOLD_DOWNGRADED,) if hold_downgraded else ()
    ruling = normalize_court_ruling(parsed, extra_warnings=extra)
    agent_call.parsed_payload = ruling.model_dump(mode="json")
    return command.with_court_ruling(ruling)


@dataclass
class DecisionOutcome:
    command: TurnCommandSet
    agent_call: AgentCall
    parsed: Optional[ParsedDecision] = None
    failure_first: Optional[ValidationFailure] = None
    failure_second: Optional[ValidationFailure] = None


def _try_parse_validate(
    text: str,
    *,
    world: WorldState,
    country_id: str,
    turn: int,
    source_agent_call_id: str,
):
    try:
        parsed = parse(text)
    except NoDecisionBlock:
        return None, None, ValidationFailure(
            ValidationCode.NO_DECISION_BLOCK,
            legal_values=[],
            original_intent=(text or "")[:200],
        )
    try:
        cmd = validate(
            parsed,
            world=world,
            country_id=country_id,
            turn=turn,
            source_agent_call_id=source_agent_call_id,
        )
        return cmd, parsed, None
    except ValidationFailure as vf:
        return None, parsed, vf


def finalize_country_decision(
    *,
    raw_text: str,
    world: WorldState,
    country_id: str,
    turn: int,
    agent_call: AgentCall,
    gateway: Optional[LlmGateway] = None,
    repair_temperature: float = 0.1,
    # v1.37：修复轮现在要完整重写 14 行决策（含三组军事动作与公开发言），
    # 400 token 容不下，被截断的输出又会以 MISSING_FIELD 降级。
    repair_max_tokens: int = 900,
) -> DecisionOutcome:
    """把首轮原始回复转为冻结命令；最多 1 次修复；失败降级 HOLD。"""
    agent_call.raw_response = raw_text or ""
    cmd, parsed, fail1 = _try_parse_validate(
        raw_text,
        world=world,
        country_id=country_id,
        turn=turn,
        source_agent_call_id=agent_call.id,
    )
    if cmd is not None and fail1 is None:
        agent_call.status = AgentCallStatus.COMPLETED
        return DecisionOutcome(
            command=_attach_ruling(
                cmd, parsed, agent_call=agent_call, hold_downgraded=False
            ),
            agent_call=agent_call,
            parsed=parsed,
        )

    agent_call.parse_errors.append(
        f"{fail1.code.value}: {fail1.original_intent[:120]}"
    )
    # 记下首次失败的错误码与合法值，导出时直接看得到“哪一行不合格”。
    agent_call.validation_code = fail1.code.value
    if fail1.legal_values:
        agent_call.parse_errors.append(
            f"LEGAL_VALUES[{fail1.code.value}]: {', '.join(str(v) for v in fail1.legal_values[:20])}"
        )
    if gateway is None:
        agent_call.status = AgentCallStatus.DEGRADED
        return DecisionOutcome(
            command=_attach_ruling(
                hold_downgrade(
                    turn=turn, country_id=country_id, source_agent_call_id=agent_call.id
                ),
                parsed,
                agent_call=agent_call,
                hold_downgraded=True,
            ),
            agent_call=agent_call,
            parsed=parsed,
            failure_first=fail1,
        )

    agent_call.status = AgentCallStatus.REPAIRING
    agent_call.repair_used = True
    # §6.5：修复轮同样只能依赖一条 user 文本；修复守则必须前置进正文，
    # 不得依赖 system 角色，也不得依赖低温度获得确定性。
    repair_user = (
        REPAIR_SYSTEM_PROMPT
        + "\n\n"
        + build_repair_prompt(
            fail1,
            raw_text,
            context_block=_repair_context_block(world, country_id),
        )
        + _ruling_preservation_clause(parsed)
    )
    try:
        result = gateway.call(
            role=LLM_ROLE_REPAIR,
            system="",
            user=repair_user,
            country_id=country_id,
            temperature=repair_temperature,
            max_tokens=repair_max_tokens,
        )
    except Exception as exc:
        agent_call.parse_errors.append(
            f"REPAIR_TRANSPORT: {type(exc).__name__}: {exc}"
        )
        agent_call.status = AgentCallStatus.DEGRADED
        return DecisionOutcome(
            command=_attach_ruling(
                hold_downgrade(
                    turn=turn, country_id=country_id, source_agent_call_id=agent_call.id
                ),
                parsed,
                agent_call=agent_call,
                hold_downgraded=True,
            ),
            agent_call=agent_call,
            parsed=parsed,
            failure_first=fail1,
        )

    agent_call.completion_tokens += int(getattr(result, "completion_tokens", 0) or 0)
    agent_call.prompt_tokens += int(getattr(result, "prompt_tokens", 0) or 0)
    # Defect-EE：raw_response 的语义是“首轮原文”（语料导出以 output_first_round 暴露）；
    # 修复轮原文已有专用字段 raw_response_repair，不得追加拼接回首轮字段，
    # 否则无法评估模型“一次写对”的能力，错误导出的截断预算也会被拼接占用。
    agent_call.repair_prompt = repair_user
    agent_call.raw_response_repair = result.text or ""

    cmd2, parsed2, fail2 = _try_parse_validate(
        result.text,
        world=world,
        country_id=country_id,
        turn=turn,
        source_agent_call_id=agent_call.id,
    )
    if cmd2 is not None and fail2 is None:
        agent_call.status = AgentCallStatus.COMPLETED
        return DecisionOutcome(
            command=_attach_ruling(
                cmd2, parsed2, parsed, agent_call=agent_call, hold_downgraded=False
            ),
            agent_call=agent_call,
            parsed=parsed2,
            failure_first=fail1,
        )

    agent_call.parse_errors.append(
        f"{fail2.code.value}: {fail2.original_intent[:120]}"
    )
    agent_call.status = AgentCallStatus.DEGRADED
    return DecisionOutcome(
        command=_attach_ruling(
            hold_downgrade(
                turn=turn, country_id=country_id, source_agent_call_id=agent_call.id
            ),
            parsed2,
            parsed,
            agent_call=agent_call,
            hold_downgraded=True,
        ),
        agent_call=agent_call,
        parsed=parsed2 or parsed,
        failure_first=fail1,
        failure_second=fail2,
    )


__all__ = [
    "REPAIR_PROMPT_TEMPLATES",
    "REPAIR_SYSTEM_PROMPT",
    "DecisionOutcome",
    "build_repair_prompt",
    "finalize_country_decision",
]
