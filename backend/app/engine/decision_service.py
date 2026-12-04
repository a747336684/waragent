"""DECISION 阶段编排：将 Step 4-6 已实现但从未接入真实回合的 Agent 决策管线
（state_compiler -> prompt_builder -> llm_gateway -> response_parser/action_validator/repair）
接入 TurnOrchestrator（Step 12 补齐集成）。

设计约束：
- 本模块不持持任何数据库事务；调用方必须在事前已加载 WorldState 快照，
  并在本模块运行期间不持有任何写事务（LLM 网络调用不得在 db.transaction() 内进行）。
- gateway=None 时为确定论降级路径：不发生任何网络调用，直接产生 DEGRADED + HOLD
  （保证无 LLM 可用时的旧 hold_stub 行为兼容，也适用于测试与 bootstrap-only 场景）。
- 单国失败（PromptBudgetExceeded / LlmError）不阻塞其他国家：逐国隔离降级。
- decide_all_countries 用线程池并发达回合内各国；实际并发上限由 LlmGateway 自己的全局/分国信号量控制。
"""
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Iterable, Optional

from app.agents.errors import LlmError, PromptBudgetExceeded, PromptEncodingError
from app.agents.llm_gateway import LLM_ROLE_LEADER, LlmGateway
from app.agents.memories import MemoryStore
from app.agents.prompt_builder import render_prompt
from app.agents.repair import finalize_country_decision
from app.agents.state_compiler import compile_decision_package
from app.agents.action_validator import hold_downgrade
from app.domain.commands import TurnCommandSet
from app.domain.enums import AgentCallStatus
from app.domain.events import AgentCall, DomainEvent
from app.domain.world import WorldState

DEFAULT_REPAIR_TEMPERATURE = 0.1
# v1.37：修复轮要完整重写十四行决策，400 token 会被截断、转而以
# MISSING_FIELD 降级，与 repair.finalize_country_decision 的默认值保持一致。
DEFAULT_REPAIR_MAX_TOKENS = 900


@dataclass
class CountryDecisionResult:
    country_id: str
    command: TurnCommandSet
    agent_call: AgentCall


def _new_agent_call_id() -> str:
    return f"ac_{uuid.uuid4().hex[:16]}"


def decide_for_country(
    *,
    world: WorldState,
    country_id: str,
    turn: int,
    memory_store: MemoryStore,
    gateway: Optional[LlmGateway],
    changes_last_turn: Iterable[str] = (),
    leader_temperature: Optional[float] = None,
    leader_max_tokens: Optional[int] = None,
    repair_temperature: float = DEFAULT_REPAIR_TEMPERATURE,
    repair_max_tokens: int = DEFAULT_REPAIR_MAX_TOKENS,
    court_memos_block: str | None = None,
) -> CountryDecisionResult:
    """为单个国家完成本回合决策。任何失败均降级为 HOLD，不向上抛异常。"""
    agent_call = AgentCall(
        id=_new_agent_call_id(),
        simulation_id=world.simulation.id,
        turn=turn,
        country_id=country_id,
        status=AgentCallStatus.GENERATING,
    )

    if gateway is None:
        agent_call.status = AgentCallStatus.DEGRADED
        agent_call.raw_response = "[no LLM gateway configured]"
        agent_call.parse_errors.append("NO_GATEWAY_CONFIGURED")
        command = hold_downgrade(
            turn=turn, country_id=country_id, source_agent_call_id=agent_call.id
        )
        return CountryDecisionResult(country_id=country_id, command=command, agent_call=agent_call)

    try:
        package = compile_decision_package(
            country_id=country_id,
            world=world,
            memory_store=memory_store,
            changes_last_turn=changes_last_turn,
            turn=turn,
        )
        rendered = render_prompt(package, court_memos_block=court_memos_block)
    except PromptEncodingError as exc:
        agent_call.status = AgentCallStatus.DEGRADED
        agent_call.parse_errors.append(f"PROMPT_ENCODING_ERROR: {exc}")
        command = hold_downgrade(
            turn=turn, country_id=country_id, source_agent_call_id=agent_call.id
        )
        return CountryDecisionResult(country_id=country_id, command=command, agent_call=agent_call)
    except PromptBudgetExceeded as exc:
        agent_call.status = AgentCallStatus.DEGRADED
        agent_call.parse_errors.append(f"PROMPT_BUDGET_EXCEEDED: {exc}")
        command = hold_downgrade(
            turn=turn, country_id=country_id, source_agent_call_id=agent_call.id
        )
        return CountryDecisionResult(country_id=country_id, command=command, agent_call=agent_call)

    try:
        result = gateway.call(
            role=LLM_ROLE_LEADER,
            # §6.5：身份与输出协议已合入 prompt_text，绝不再依赖 system 角色投递。
            system="",
            user=rendered.prompt_text,
            country_id=country_id,
            temperature=leader_temperature,
            max_tokens=leader_max_tokens,
        )
    except PromptEncodingError as exc:
        agent_call.status = AgentCallStatus.DEGRADED
        agent_call.parse_errors.append(f"PROMPT_ENCODING_ERROR: {exc}")
        command = hold_downgrade(
            turn=turn, country_id=country_id, source_agent_call_id=agent_call.id
        )
        return CountryDecisionResult(country_id=country_id, command=command, agent_call=agent_call)
    except LlmError as exc:
        agent_call.status = AgentCallStatus.DEGRADED
        agent_call.parse_errors.append(f"LEADER_TRANSPORT: {type(exc).__name__}: {exc}")
        command = hold_downgrade(
            turn=turn, country_id=country_id, source_agent_call_id=agent_call.id
        )
        return CountryDecisionResult(country_id=country_id, command=command, agent_call=agent_call)

    agent_call.prompt_tokens = result.prompt_tokens
    agent_call.completion_tokens = result.completion_tokens
    agent_call.latency_ms = result.latency_ms
    # 记录完整 prompt 与模型名，供“导出所有 AI 回复”排查使用。
    # §6.5：记的必须是「实际发送的请求全文」，而不是渲染意图。
    agent_call.prompt_system = ""
    agent_call.prompt_user = getattr(result, "request_text", "") or rendered.prompt_text
    agent_call.transport_profile = getattr(result, "transport_profile", "") or ""
    # LlmGateway 将配置存为公开属性 self.config（无 _config）。
    # 旧写法读 _config 永远拿不到值，导致语料导出的模型名恒为空。
    # 两个属性名都兼容，避免测试替身/自定义网关实现变化后再次静默失效。
    _gw_cfg = getattr(gateway, "config", None)
    if _gw_cfg is None:
        _gw_cfg = getattr(gateway, "_config", None)
    agent_call.model = getattr(_gw_cfg, "model", "") or ""

    outcome = finalize_country_decision(
        raw_text=result.text,
        world=world,
        country_id=country_id,
        turn=turn,
        agent_call=agent_call,
        gateway=gateway,
        repair_temperature=repair_temperature,
        repair_max_tokens=repair_max_tokens,
    )
    return CountryDecisionResult(
        country_id=country_id, command=outcome.command, agent_call=outcome.agent_call
    )


def decide_all_countries(
    *,
    world: WorldState,
    turn: int,
    memory_store: MemoryStore,
    gateway: Optional[LlmGateway],
    changes_by_country: Optional[dict[str, list[str]]] = None,
    country_gateways: Optional[dict[str, LlmGateway]] = None,
    leader_temperature: Optional[float] = None,
    leader_max_tokens: Optional[int] = None,
    repair_temperature: float = DEFAULT_REPAIR_TEMPERATURE,
    repair_max_tokens: int = DEFAULT_REPAIR_MAX_TOKENS,
    max_workers: int = 8,
) -> list[CountryDecisionResult]:
    """并发对本回合每个国家进行决策。按 country_id 字典序返回（确定性）。

    ``country_gateways`` 非空时，每国使用自己的网关（即“各国分配不同模型”）；
    未列出的国家回退到全局 ``gateway``。降级判定仍逐国独立：某国模型不可用
    只会让该国 HOLD，不会拖垮其他国家。
    """
    changes_by_country = changes_by_country or {}
    country_gateways = country_gateways or {}
    # 出局国不再决策：既避免幽灵国家继续发命令，也省掉它的 LLM 调用。
    country_ids = [
        cid
        for cid in sorted(world.countries.keys())
        if not getattr(world.countries[cid], "eliminated", False)
    ]

    def _gw_for(cid: str) -> Optional[LlmGateway]:
        return country_gateways.get(cid, gateway)

    def _run(cid: str) -> CountryDecisionResult:
        return decide_for_country(
            world=world,
            country_id=cid,
            turn=turn,
            memory_store=memory_store,
            gateway=_gw_for(cid),
            changes_last_turn=changes_by_country.get(cid, ()),
            leader_temperature=leader_temperature,
            leader_max_tokens=leader_max_tokens,
            repair_temperature=repair_temperature,
            repair_max_tokens=repair_max_tokens,
        )

    if all(_gw_for(cid) is None for cid in country_ids) or len(country_ids) <= 1:
        results = [_run(cid) for cid in country_ids]
    else:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(country_ids))) as pool:
            results = list(pool.map(_run, country_ids))

    return sorted(results, key=lambda r: r.country_id)


def changes_by_country(
    prior_events: list[DomainEvent], country_ids: Iterable[str]
) -> dict[str, list[str]]:
    """根据上一回合事件及其可见性，为每个国家构造 CHANGES_SINCE_LAST_TURN 文本列表。

    按 sequence 排序；每国最多取 12 条（prompt_builder 自己会再裁剪到最小 5条）。

    修复：许多引擎事件（动员、边境部署、经济结算、内政等）出于 GOD_VIEW / 时间线
    展示需要而整体标记为 ``EventVisibility.public()``，但这不代表该事件的内容应当
    出现在其他国家自己的 CHANGES_SINCE_LAST_TURN 里——后者是喂给该国 LLM 的决策提示词，
    必须遵守 state_compiler 声明的硬约束（不得写入他国精确兵力/财政真值、不得写入他国
    内部事务）。因此这一层在可见性判断之外，额外要求该国必须是事件的当事方
    （``actor_country_ids`` 或 ``subject_ids`` 包含该国），否则即使 visibility=public
    也不计入该国的“本回合变化”列表。
    """
    ordered = sorted(prior_events, key=lambda e: e.sequence)
    out: dict[str, list[str]] = {cid: [] for cid in country_ids}
    for ev in ordered:
        for cid in country_ids:
            if len(out[cid]) >= 12:
                continue
            if not ev.visibility.is_visible_to(cid):
                continue
            if cid not in ev.actor_country_ids and cid not in ev.subject_ids:
                continue
            out[cid].append(ev.description)
    return out


__all__ = [
    "CountryDecisionResult",
    "decide_for_country",
    "decide_all_countries",
    "changes_by_country",
]
