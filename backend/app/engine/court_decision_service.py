"""五席朝议编排（施工文档 §7 / Commit 4 `three-wave-court-orchestrator`）。

本模块把 Commit 3 交付的奏报管线（court_state_compiler -> memo_parser ->
memo_validator -> minister_repair）接进真正的三波调度：

    第一波 LIMITS   ：所有国家的 财政 ‖ 内政
    ——— 屏障：全部完成或降级后才开第二波 ———
    第二波 REQUESTS ：所有国家的 军务 ‖ 外务（读得到第一波两条线）
    ——— 屏障 ———
    第三波 RULING   ：所有国家的君主

设计约束（逐条对应施工文档）：

- §3.3 中央调度器：**一个**线程池铺平「所有国家 × 本波席位」，不采用
  「每国一个外层线程、线程内再开池」的嵌套并发。
- §7.2 并发键是 ``country_id``；席位只作日志标签，不拼进并发键。
- §7.3 无论是否有网关，每国每回合恒定产出 **5 条逻辑席位调用记录**。
- §7.4 席位级异常被捕获并转成 ``SeatResult``；某席失败不影响同波另一席，
  某国失败不影响其他国家。只有世界不变量/持久化类系统错误才向上抛。
- §2.5 失败不造假：修不好的奏报只产生 ``SICK``，不补「合理默认奏报」。
- 运行时传输策略：大臣与君主共用当前网关的 ``transport_retries``；重试耗尽后
  才称病，且不再发语义修复请求。

本模块**不**做的事（属于后续提交，不得提前实现）：

- 君主裁断附加字段的归一（``CourtRulingNormalizer``）—— §5.5，归 Commit 5。
- 上限记账与越线报告（``court_limits.py``）—— §8.2，归 Commit 6。
- 阳奉阴违、预测应验、信任、人事、纪要 —— §9–§12，归 Commit 6–8。
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Optional, Protocol, Sequence

from app.agents.court_state_compiler import (
    OUTPUT_CONTRACT_VERSION,
    CourtViewPackage,
    StateFacts,
    compile_court_view,
    compile_state_facts,
    memo_context_for,
)
from app.agents.action_validator import hold_downgrade
from app.agents.errors import LlmError, PromptBudgetExceeded, PromptEncodingError
from app.agents.llm_gateway import LLM_ROLE_MINISTER, LlmGateway
from app.agents.memo_validator import build_advisory_limits
from app.agents.minister_repair import SeatResult, finalize_minister_memo
from app.agents.seat_prompt_renderer import (
    render_court_memos_block,
    render_seat_prompt,
)
from app.domain.commands import TurnCommandSet
from app.domain.court import (
    MINISTER_SEATS,
    CourtRuling,
    CourtSeat,
    CourtState,
    CourtWave,
    SeatOutcome,
)
from app.domain.court_memos import AdvisoryLimits, CourtMemo, FinanceMemo, InteriorMemo
from app.engine.civ_court_hooks import stash_policy_shift_inputs
from app.domain.enums import AgentCallStatus
from app.domain.events import AgentCall
from app.domain.world import WorldState
from app.engine.decision_service import (
    DEFAULT_REPAIR_MAX_TOKENS,
    DEFAULT_REPAIR_TEMPERATURE,
    decide_for_country,
)

log = logging.getLogger("waragent.court")

# 第一波与第二波各含两席，第三波一席。顺序固定，供确定性排序与测试断言。
LIMIT_WAVE_SEATS: tuple[CourtSeat, ...] = (
    CourtSeat.FINANCE_MINISTER,
    CourtSeat.INTERIOR_MINISTER,
)
REQUEST_WAVE_SEATS: tuple[CourtSeat, ...] = (
    CourtSeat.WAR_MINISTER,
    CourtSeat.FOREIGN_MINISTER,
)
RULING_WAVE_SEATS: tuple[CourtSeat, ...] = (CourtSeat.MONARCH,)

WAVE_SEATS: dict[CourtWave, tuple[CourtSeat, ...]] = {
    CourtWave.LIMITS: LIMIT_WAVE_SEATS,
    CourtWave.REQUESTS: REQUEST_WAVE_SEATS,
    CourtWave.RULING: RULING_WAVE_SEATS,
}

# §7.3 调用预算常量。每国每回合逻辑席位记录恒为 5；网络请求最少 5、最多 10
# （四臣各可一次结构修复 + 君主沿用旧的一次语义修复）。此预算不计入运行时
# 可配置的传输重试，因为其上限由 gateway.config.transport_retries 决定。
LOGICAL_SEAT_RECORDS_PER_COUNTRY = 5
NETWORK_CALLS_MIN_PER_COUNTRY = 5
NETWORK_CALLS_MAX_PER_COUNTRY = 10

# 大臣的传输重试次数不再单独硬编码；直接继承当前网关的总重试设置，
# 这样设置页的 transport_retries 同时作用于四席与君主。
MINISTER_TEMPERATURE = 0.6
MINISTER_MAX_TOKENS = 700


# --------------------------------------------------------------- 提示词渲染


class SeatPromptRenderer(Protocol):
    """席位提示词渲染器接口。

    施工文档扉页明确「本页不抄写任何提示词正文；提示词只作为外部契约接入」，
    因此本模块只定义接口并注入实现，不在代码里内联人格与训诫文本。
    """

    def __call__(self, view: CourtViewPackage) -> tuple[str, str]:
        """渲染一席的提示词。

        Args:
            view: 该席的受限视图包。

        Returns:
            ``(system, user)`` 两段文本。兼容接口不支持 system 角色时由网关合并。
        """
        ...


def render_seat_prompt_stub(view: CourtViewPackage) -> tuple[str, str]:
    """STUB：仅渲染结构化事实与字段契约的最小提示词。

    **这是占位实现，不是最终提示词。** 它刻意只输出机器字段清单与本席可见事实，
    不含任何人格、执念、语气或训诫正文——那些住在《五席提示词全文》文档里，
    由后续提交的渲染器按席位注入。保留本函数是为了让三波调度可以端到端跑通并
    被真实网关烟测，而不是冒充完成品。

    Args:
        view: 该席的受限视图包。

    Returns:
        ``(system, user)``；system 恒为空串（§6.5 身份段一律合并进 user）。

    Raises:
        ValueError: ``view`` 缺少席位或模拟标识等必需字段。
    """
    if view.seat is None:
        raise ValueError("视图包缺少席位，无法渲染提示词")
    if not view.simulation_id:
        raise ValueError("视图包缺少 simulation_id，无法渲染提示词")

    lines: list[str] = [
        f"[STUB PROMPT v{OUTPUT_CONTRACT_VERSION}] 席位={view.seat.value}",
        f"回合={view.turn} 国家={view.country_id}",
        f"信任档={view.trust_band or '未知'}",
        "",
        "# 可见事实",
        repr(view.visible_facts),
    ]
    if view.legal_actions is not None:
        lines.extend(["", "# 合法动作", repr(view.legal_actions)])
    if view.private_memories:
        lines.append("")
        lines.append("# 本席私有记忆")
        for entry in view.private_memories:
            lines.append(f"- T{entry.turn} [{entry.kind}] {entry.text}")
    if view.last_readback is not None:
        lines.extend(["", "# 上回合回读", repr(view.last_readback)])
    lines.extend(["", "# 输出契约", "按《五席提示词全文》对应附录输出 <MEMO> 块。"])
    return "", "\n".join(lines)


# --------------------------------------------------------------- 波次调度器


@dataclass(frozen=True)
class SeatTiming:
    """单个席位任务的执行时间戳（单调时钟，秒）。"""

    country_id: str
    seat: CourtSeat
    started_at: float
    finished_at: float

    @property
    def duration(self) -> float:
        """任务耗时（秒）。"""
        return self.finished_at - self.started_at


@dataclass(frozen=True)
class WaveTiming:
    """一整波的执行时间戳，供屏障断言使用（§15 Commit 4 DoD）。"""

    wave: CourtWave
    started_at: float
    finished_at: float
    seat_timings: tuple[SeatTiming, ...]

    @property
    def earliest_start(self) -> Optional[float]:
        """本波最早开始的任务时间戳；无任务时为 ``None``。"""
        return min((t.started_at for t in self.seat_timings), default=None)

    @property
    def latest_finish(self) -> Optional[float]:
        """本波最晚结束的任务时间戳；无任务时为 ``None``。"""
        return max((t.finished_at for t in self.seat_timings), default=None)

    def max_overlap(self) -> int:
        """本波内任意时刻的最大并行任务数。

        用扫描线算法统计区间重叠度。结束早于开始的退化区间按零长度处理。

        Returns:
            最大重叠数；无任务时为 0。
        """
        events: list[tuple[float, int]] = []
        for t in self.seat_timings:
            start = t.started_at
            end = max(t.finished_at, t.started_at)
            events.append((start, 1))
            events.append((end, -1))
        # 同一时刻先结束后开始，避免把「首尾相接」误判为重叠。
        events.sort(key=lambda e: (e[0], e[1]))
        cur = 0
        best = 0
        for _ts, delta in events:
            cur += delta
            best = max(best, cur)
        return best


class CourtWaveScheduler:
    """中央波次调度器（§3.3）。

    一个共享线程池铺平「所有国家 × 本波席位」的任务；**不**做嵌套并发。
    实际的在飞请求数由 ``LlmConcurrencyCoordinator`` 的全局/分国信号量兜底，
    线程池只决定「有多少任务可以同时排队等名额」。

    Args:
        max_workers: 线程池大小上限，必须 >= 1。

    Raises:
        ValueError: ``max_workers`` 小于 1。
    """

    def __init__(self, *, max_workers: int = 8) -> None:
        if int(max_workers) < 1:
            raise ValueError(f"max_workers 必须 >= 1，实为 {max_workers!r}")
        self._max_workers = int(max_workers)

    @property
    def max_workers(self) -> int:
        """线程池大小上限。"""
        return self._max_workers

    def run_wave(
        self,
        *,
        wave: CourtWave,
        tasks: Sequence[tuple[str, CourtSeat]],
        runner: Callable[[str, CourtSeat], None],
    ) -> WaveTiming:
        """并行执行一波任务，全部结束后才返回（屏障语义）。

        Args:
            wave: 本波标识，仅用于时间戳记录与日志。
            tasks: ``(country_id, seat)`` 列表。空列表是合法输入。
            runner: 席位执行函数。**必须自行吞掉席位级异常**；本方法仍会兜底
                捕获并记日志，以保证一个席位炸掉不会取消同波其他任务（§7.4）。

        Returns:
            WaveTiming: 含本波起止时间与每个席位任务的时间戳。

        Raises:
            ValueError: ``tasks`` 中出现重复的 ``(country_id, seat)`` 组合。
        """
        seen: set[tuple[str, str]] = set()
        for country_id, seat in tasks:
            key = (country_id, seat.value)
            if key in seen:
                raise ValueError(f"同一波内出现重复席位任务: {key}")
            seen.add(key)

        timings: list[SeatTiming] = []
        timings_lock = threading.Lock()
        wave_started = time.monotonic()

        def _wrapped(item: tuple[str, CourtSeat]) -> None:
            country_id, seat = item
            started = time.monotonic()
            try:
                runner(country_id, seat)
            except Exception:  # noqa: BLE001 — §7.4 席位级异常不得取消同波其他任务
                log.exception(
                    "court seat task crashed: wave=%s country=%s seat=%s",
                    wave.value,
                    country_id,
                    seat.value,
                )
            finally:
                finished = time.monotonic()
                with timings_lock:
                    timings.append(
                        SeatTiming(
                            country_id=country_id,
                            seat=seat,
                            started_at=started,
                            finished_at=finished,
                        )
                    )

        if len(tasks) > 1:
            with ThreadPoolExecutor(
                max_workers=min(self._max_workers, len(tasks)),
                thread_name_prefix=f"court-{wave.value.lower()}",
            ) as pool:
                list(pool.map(_wrapped, list(tasks)))
        else:
            for item in tasks:
                _wrapped(item)

        wave_finished = time.monotonic()
        ordered = tuple(
            sorted(timings, key=lambda t: (t.country_id, t.seat.value))
        )
        return WaveTiming(
            wave=wave,
            started_at=wave_started,
            finished_at=wave_finished,
            seat_timings=ordered,
        )


# --------------------------------------------------------------- 会话与结果

_WAVE_BY_SEAT: dict[CourtSeat, CourtWave] = {
    CourtSeat.FINANCE_MINISTER: CourtWave.LIMITS,
    CourtSeat.INTERIOR_MINISTER: CourtWave.LIMITS,
    CourtSeat.WAR_MINISTER: CourtWave.REQUESTS,
    CourtSeat.FOREIGN_MINISTER: CourtWave.REQUESTS,
    CourtSeat.MONARCH: CourtWave.RULING,
}


def session_id_for(*, world: WorldState, turn: int, country_id: str) -> str:
    """生成确定性的朝议会话 ID。

    按§2.7不得使用内置 ``hash()``（跨进程加盐不稳定），改用 sha256。
    同一局、同一回合、同一国家重跑必得到相同 ID，便于幂等重放与对账。

    Args:
        world: 世界状态（取 ``simulation.id`` 与 ``random_seed``）。
        turn: 回合号。
        country_id: 国家 ID。

    Returns:
        ``cs_`` 前缀 + 16 位十六进制摘要。
    """
    seed = world.simulation.random_seed
    material = f"{world.simulation.id}|{seed}|{turn}|{country_id}|court-session-v1"
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
    return f"cs_{digest}"


@dataclass
class CourtSession:
    """单国单回合的朝议会话。可变，随三波推进逐步填充。

    为什么可变：三波之间有屏障，每波只写自己那几个席位的格子，
    屏障保证了读写不会交叉，因此不需要每波拷贝一份不可变快照。
    """

    session_id: str
    country_id: str
    turn: int
    facts: StateFacts
    court_state: Optional[CourtState] = None
    views: dict[CourtSeat, CourtViewPackage] = field(default_factory=dict)
    seat_results: dict[CourtSeat, SeatResult] = field(default_factory=dict)
    limits: Optional[AdvisoryLimits] = None
    ruling: Optional[CourtRuling] = None
    command: Optional[TurnCommandSet] = None

    def memo_for(self, seat: CourtSeat) -> Optional[CourtMemo]:
        """取某席的奏报；未跑、称病或无奏时返回 ``None``。"""
        result = self.seat_results.get(seat)
        return None if result is None else result.memo

    def agent_calls_sorted(self) -> list[AgentCall]:
        """按§12 席位顺序返回本会话的调用记录。

        Returns:
            按 ``COURT_SEAT_ORDER`` 稳定排序的列表。缺席不补占位；
            完整性由 :meth:`to_result` 校验。
        """
        ordered: list[AgentCall] = []
        for seat in (*MINISTER_SEATS, CourtSeat.MONARCH):
            result = self.seat_results.get(seat)
            if result is not None and result.agent_call is not None:
                ordered.append(result.agent_call)
        return ordered

    def to_result(self) -> "CourtSessionResult":
        """冻结为不可变结果。

        Returns:
            CourtSessionResult: 含恰好五条逻辑席位记录的会话结果。

        Raises:
            ValueError: 席位结果不足五席、调用记录不足五条，或尚未产出命令/上限。
                这属于编排器自身的契约破坏（非席位级失败），必须向上抛。
        """
        missing = [s.value for s in (*MINISTER_SEATS, CourtSeat.MONARCH) if s not in self.seat_results]
        if missing:
            raise ValueError(
                f"朝议会话 {self.session_id} 缺少席位结果: {missing}"
            )
        calls = self.agent_calls_sorted()
        if len(calls) != LOGICAL_SEAT_RECORDS_PER_COUNTRY:
            raise ValueError(
                f"朝议会话 {self.session_id} 应恰好有 "
                f"{LOGICAL_SEAT_RECORDS_PER_COUNTRY} 条逻辑席位记录，实为 {len(calls)}"
            )
        if self.limits is None:
            raise ValueError(f"朝议会话 {self.session_id} 尚未结算两条咨询线")
        if self.command is None:
            raise ValueError(f"朝议会话 {self.session_id} 尚未产出官方命令")
        return CourtSessionResult(
            session_id=self.session_id,
            country_id=self.country_id,
            turn=self.turn,
            seat_results=dict(self.seat_results),
            limits=self.limits,
            ruling=self.ruling,
            command=self.command,
            agent_calls=calls,
        )


@dataclass(frozen=True)
class CourtSessionResult:
    """一国一回合的朝议结果（§7.1 结构契约）。

    Attributes:
        session_id: 确定性会话 ID。
        country_id: 国家 ID。
        turn: 回合号。
        seat_results: 五席的执行结果（含称病）。
        limits: 本回合的两条咨询线。
        ruling: 君主裁断。**Commit 4 恒为** ``None``，归一器属 Commit 5。
        command: 官方命令集。
        agent_calls: 恰好五条逻辑席位记录，按席位顺序排列。
    """

    session_id: str
    country_id: str
    turn: int
    seat_results: dict[CourtSeat, SeatResult]
    limits: AdvisoryLimits
    ruling: Optional[CourtRuling]
    command: TurnCommandSet
    agent_calls: list[AgentCall]


def compile_court_session(
    *,
    world: WorldState,
    country_id: str,
    turn: int,
    session_id: Optional[str] = None,
) -> CourtSession:
    """编译一国的朝议会话底座（§7.1）。

    只做事实编译与席位状态查找，**不**发起任何网络调用，以便在写事务之外调度。

    Args:
        world: 世界状态。
        country_id: 国家 ID，必须存在于 ``world.countries``。
        turn: 回合号，必须 >= 1。
        session_id: 可选的外部会话 ID；缺省时用 :func:`session_id_for` 生成。

    Returns:
        CourtSession: 已填好 ``facts`` 与 ``court_state`` 的空白会话。

    Raises:
        ValueError: ``turn`` 小于 1，或 ``country_id`` 不在世界中。
    """
    if int(turn) < 1:
        raise ValueError(f"turn 必须 >= 1，实为 {turn!r}")
    if country_id not in world.countries:
        raise ValueError(f"世界中不存在国家 {country_id!r}")
    facts = compile_state_facts(country_id=country_id, world=world, turn=turn)
    court_state = world.courts.get(country_id) if world.courts else None
    return CourtSession(
        session_id=session_id or session_id_for(world=world, turn=turn, country_id=country_id),
        country_id=country_id,
        turn=turn,
        facts=facts,
        court_state=court_state,
    )


def _new_seat_agent_call(
    *, session: CourtSession, world: WorldState, seat: CourtSeat, gateway: Optional[LlmGateway]
) -> AgentCall:
    """为一席创建调用记录占位（已打好席位/波次/会话标签）。"""
    call = AgentCall.stub_template(
        simulation_id=world.simulation.id,
        turn=session.turn,
        country_id=session.country_id,
    )
    call.seat = seat
    call.wave = _WAVE_BY_SEAT[seat]
    call.court_session_id = session.session_id
    if gateway is not None:
        call.model = gateway.config.model
    return call


def _run_minister_seat(
    *,
    session: CourtSession,
    world: WorldState,
    seat: CourtSeat,
    gateway: Optional[LlmGateway],
    prompt_renderer: SeatPromptRenderer,
    repair_temperature: float,
    repair_max_tokens: int,
) -> SeatResult:
    """跑完一位大臣：编视图 -> 渲提示词 -> 调用 -> 解析/校验/修复。

    Args:
        session: 所属会话。第二波席位要求 ``session.limits`` 已就绪。
        world: 世界状态。
        seat: 四个大臣席位之一。
        gateway: 网关；``None`` 时不发网络请求，直接走称病路径。
        prompt_renderer: 席位提示词渲染器。
        repair_temperature: 结构修复轮温度。
        repair_max_tokens: 结构修复轮输出上限。

    Returns:
        SeatResult: 成功/修复成功/称病三种结局之一，总带一条 ``agent_call``。

    Raises:
        ValueError: 传入非大臣席位，或第二波席位缺少咨询线。
            这两者都是编排器 bug，不得静默降级。
    """
    if seat not in MINISTER_SEATS:
        raise ValueError(f"{seat.value} 不是大臣席位")
    if seat in REQUEST_WAVE_SEATS and session.limits is None:
        raise ValueError(
            f"第二波席位 {seat.value} 在两条咨询线就绪前被调度（屏障被破坏）"
        )

    view = compile_court_view(
        seat=seat,
        facts=session.facts,
        world=world,
        court_state=session.court_state,
        advisory_limits=session.limits,
    )
    session.views[seat] = view
    context = memo_context_for(view, world=world)
    agent_call = _new_seat_agent_call(
        session=session, world=world, seat=seat, gateway=gateway
    )
    try:
        system, user = prompt_renderer(view)
    except PromptEncodingError as exc:
        agent_call.parse_errors.append(f"PROMPT_ENCODING_ERROR: {exc}")
        return _terminal_minister_failure(
            seat=seat,
            agent_call=agent_call,
            code="PROMPT_ENCODING_ERROR",
            reason="提示词含不可恢复乱码，已阻止发送并称病",
        )
    agent_call.prompt_system = system
    agent_call.prompt_user = user

    if gateway is None:
        agent_call.parse_errors.append("NO_GATEWAY_CONFIGURED")
        return _terminal_minister_failure(
            seat=seat,
            agent_call=agent_call,
            code="NO_GATEWAY_CONFIGURED",
            reason="未配置大臣模型网关，已称病",
        )

    try:
        result = gateway.call(
            role=LLM_ROLE_MINISTER,
            system=system,
            user=user,
            country_id=session.country_id,
            seat=seat.value,
            temperature=MINISTER_TEMPERATURE,
            max_tokens=MINISTER_MAX_TOKENS,
            transport_retries=gateway.config.transport_retries,
        )
        raw_text = result.text
        agent_call.raw_response = raw_text
        agent_call.prompt_tokens = result.prompt_tokens
        agent_call.completion_tokens = result.completion_tokens
        agent_call.latency_ms = result.latency_ms
        agent_call.transport_profile = result.transport_profile
    except PromptEncodingError as exc:
        agent_call.parse_errors.append(f"PROMPT_ENCODING_ERROR: {exc}")
        return _terminal_minister_failure(
            seat=seat,
            agent_call=agent_call,
            code="PROMPT_ENCODING_ERROR",
            reason="提示词含不可恢复乱码，已阻止发送并称病",
        )
    except PromptBudgetExceeded as exc:
        agent_call.parse_errors.append(f"PROMPT_BUDGET_EXCEEDED: {exc}")
        return _terminal_minister_failure(
            seat=seat,
            agent_call=agent_call,
            code="PROMPT_BUDGET_EXCEEDED",
            reason="提示词预算超限，已称病",
        )
    except LlmError as exc:
        # 已耗尽当前网关配置的传输重试；传输失败后称病，也不再发语义修复请求。
        agent_call.parse_errors.append(
            f"MINISTER_TRANSPORT: {type(exc).__name__}: {exc}"
        )
        return _terminal_minister_failure(
            seat=seat,
            agent_call=agent_call,
            code="MINISTER_TRANSPORT",
            reason=f"大臣传输失败（{type(exc).__name__}），已称病",
        )

    return finalize_minister_memo(
        raw_text=raw_text,
        seat=seat,
        context=context,
        agent_call=agent_call,
        gateway=gateway,
        repair_temperature=repair_temperature,
        repair_max_tokens=repair_max_tokens,
    )


def _terminal_minister_failure(
    *,
    seat: CourtSeat,
    agent_call: AgentCall,
    code: str,
    reason: str,
) -> SeatResult:
    """把尚未取得模型原文的终态失败准确地记录为称病。

    传输失败、提示词预算超限和未配置网关均没有可解析的模型回复。
    这些路径此前会继续尝试解析空字符串，导致诊断主码被错误覆盖为
    ``NO_MEMO_BLOCK``。这里直接结束，保留实际根因且不触发修复轮。
    """
    agent_call.status = AgentCallStatus.DEGRADED
    agent_call.seat_outcome = SeatOutcome.SICK
    agent_call.validation_code = code
    return SeatResult(
        seat=seat,
        memo=None,
        outcome=SeatOutcome.SICK,
        reason=reason,
        agent_call=agent_call,
    )


# --------------------------------------------------------------- 三波执行


def _sick_seat_result(
    *,
    session: CourtSession,
    world: WorldState,
    seat: CourtSeat,
    gateway: Optional[LlmGateway],
    reason: str,
) -> SeatResult:
    """把席位级异常转成称病结果（§7.4）。

    不伪造奏报（§2.5 失败不造假），只留下带原因的空席记录。

    Args:
        session: 所属会话。
        world: 世界状态。
        seat: 出错的席位。
        gateway: 网关（仅用于回填模型名）。
        reason: 机器可读的失败原因。

    Returns:
        SeatResult: ``outcome=SICK``，其 ``agent_call.status`` 为 ``DEGRADED``（D-22）。
    """
    call = _new_seat_agent_call(session=session, world=world, seat=seat, gateway=gateway)
    call.status = AgentCallStatus.DEGRADED
    call.seat_outcome = SeatOutcome.SICK
    call.parse_errors.append(reason)
    return SeatResult(
        seat=seat,
        memo=None,
        outcome=SeatOutcome.SICK,
        reason=reason,
        agent_call=call,
    )


def _minister_wave(
    *,
    wave: CourtWave,
    seats: tuple[CourtSeat, ...],
    sessions: Sequence[CourtSession],
    world: WorldState,
    gateway: Optional[LlmGateway],
    country_gateways: Optional[dict[str, LlmGateway]],
    scheduler: CourtWaveScheduler,
    prompt_renderer: SeatPromptRenderer,
    repair_temperature: float,
    repair_max_tokens: int,
) -> WaveTiming:
    """执行一波大臣任务（底层实现，供第一/第二波复用）。"""
    by_country = {s.country_id: s for s in sessions}
    tasks: list[tuple[str, CourtSeat]] = [
        (s.country_id, seat) for s in sessions for seat in seats
    ]

    def _runner(country_id: str, seat: CourtSeat) -> None:
        session = by_country[country_id]
        gw = (country_gateways or {}).get(country_id, gateway)
        try:
            result = _run_minister_seat(
                session=session,
                world=world,
                seat=seat,
                gateway=gw,
                prompt_renderer=prompt_renderer,
                repair_temperature=repair_temperature,
                repair_max_tokens=repair_max_tokens,
            )
        except Exception as exc:  # noqa: BLE001 — §7.4 席位级失败只困在本席
            log.exception(
                "minister seat failed: country=%s seat=%s", country_id, seat.value
            )
            result = _sick_seat_result(
                session=session,
                world=world,
                seat=seat,
                gateway=gw,
                reason=f"SEAT_ORCHESTRATION_ERROR: {type(exc).__name__}: {exc}",
            )
        session.seat_results[seat] = result

    return scheduler.run_wave(wave=wave, tasks=tasks, runner=_runner)


def run_limit_wave(
    *,
    sessions: Sequence[CourtSession],
    world: WorldState,
    gateway: Optional[LlmGateway] = None,
    country_gateways: Optional[dict[str, LlmGateway]] = None,
    scheduler: Optional[CourtWaveScheduler] = None,
    prompt_renderer: SeatPromptRenderer = render_seat_prompt,
    repair_temperature: float = 0.1,
    repair_max_tokens: int = 700,
) -> WaveTiming:
    """第一波：所有国家的财政 ‖ 内政，并结算两条咨询线（§3.3 / §7.1）。

    本函数返回时保证：每个会话的 ``limits`` 已就绪（包括称病降级路径），
    因此第二波可以安全开跑。这就是屏障。

    Args:
        sessions: 待执行的会话列表。
        world: 世界状态。
        gateway: 默认网关；``None`` 时四臣全部称病且不发网络请求。
        country_gateways: 分国网关覆盖（各国随机模型模式）。
        scheduler: 中央调度器；缺省新建一个。
        prompt_renderer: 席位提示词渲染器。
        repair_temperature: 结构修复轮温度。
        repair_max_tokens: 结构修复轮输出上限。

    Returns:
        WaveTiming: 本波时间戳，供屏障与重叠性断言。

    Raises:
        ValueError: 会话列表中出现重复国家。
    """
    _reject_duplicate_countries(sessions)
    scheduler = scheduler or CourtWaveScheduler()
    timing = _minister_wave(
        wave=CourtWave.LIMITS,
        seats=LIMIT_WAVE_SEATS,
        sessions=sessions,
        world=world,
        gateway=gateway,
        country_gateways=country_gateways,
        scheduler=scheduler,
        prompt_renderer=prompt_renderer,
        repair_temperature=repair_temperature,
        repair_max_tokens=repair_max_tokens,
    )
    # 屏障之后才结算：此时两席均已完成或降级。
    for session in sessions:
        session.limits = _build_limits(session)
    return timing


def _build_limits(session: CourtSession) -> AdvisoryLimits:
    """由第一波结果结算两条咨询线（§5.4 称病回退）。

    财政称病 -> 上限退化为回合初真实存量；内政称病 -> 人力退回预备人力、
    稳定代价标记为未知（不伪造 0）。具体映射由 ``build_advisory_limits`` 实现。
    """
    finance_memo = session.memo_for(CourtSeat.FINANCE_MINISTER)
    interior_memo = session.memo_for(CourtSeat.INTERIOR_MINISTER)
    return build_advisory_limits(
        finance_memo=finance_memo if isinstance(finance_memo, FinanceMemo) else None,
        interior_memo=interior_memo if isinstance(interior_memo, InteriorMemo) else None,
        stock_gold=int(session.facts.ledger.treasury),
        stock_manpower=int(session.facts.manpower.available),
        stock_food=int(session.facts.ledger.food_stock),
    )


def run_request_wave(
    *,
    sessions: Sequence[CourtSession],
    world: WorldState,
    gateway: Optional[LlmGateway] = None,
    country_gateways: Optional[dict[str, LlmGateway]] = None,
    scheduler: Optional[CourtWaveScheduler] = None,
    prompt_renderer: SeatPromptRenderer = render_seat_prompt,
    repair_temperature: float = 0.1,
    repair_max_tokens: int = 700,
) -> WaveTiming:
    """第二波：所有国家的军务 ‖ 外务（§3.3 / §7.1）。

    两席只读**本国**第一波产出的两条线，不读同波另一奉奏——这由
    ``compile_court_view`` 的白名单视图保证，本函数不额外传递任何奏报。

    Args:
        sessions: 待执行的会话列表，均应已完成第一波。
        world: 世界状态。
        gateway: 默认网关。
        country_gateways: 分国网关覆盖。
        scheduler: 中央调度器。
        prompt_renderer: 席位提示词渲染器。
        repair_temperature: 结构修复轮温度。
        repair_max_tokens: 结构修复轮输出上限。

    Returns:
        WaveTiming: 本波时间戳。

    Raises:
        ValueError: 会话重复，或某会话尚未结算咨询线（屏障被破坏）。
    """
    _reject_duplicate_countries(sessions)
    for session in sessions:
        if session.limits is None:
            raise ValueError(
                f"会话 {session.session_id} 尚未结算咨询线，第二波不得开跑"
            )
    scheduler = scheduler or CourtWaveScheduler()
    return _minister_wave(
        wave=CourtWave.REQUESTS,
        seats=REQUEST_WAVE_SEATS,
        sessions=sessions,
        world=world,
        gateway=gateway,
        country_gateways=country_gateways,
        scheduler=scheduler,
        prompt_renderer=prompt_renderer,
        repair_temperature=repair_temperature,
        repair_max_tokens=repair_max_tokens,
    )


def _reject_duplicate_countries(sessions: Sequence[CourtSession]) -> None:
    """同一批会话中不得出现重复国家（否则席位结果会互相覆盖）。"""
    seen: set[str] = set()
    for s in sessions:
        if s.country_id in seen:
            raise ValueError(f"会话列表中出现重复国家: {s.country_id}")
        seen.add(s.country_id)


def run_monarch_wave(
    *,
    sessions: Sequence[CourtSession],
    world: WorldState,
    memory_store,
    gateway: Optional[LlmGateway] = None,
    country_gateways: Optional[dict[str, LlmGateway]] = None,
    scheduler: Optional[CourtWaveScheduler] = None,
    changes_by_country: Optional[dict[str, list[str]]] = None,
    leader_temperature: Optional[float] = None,
    leader_max_tokens: Optional[int] = None,
    repair_temperature: float = DEFAULT_REPAIR_TEMPERATURE,
    repair_max_tokens: int = DEFAULT_REPAIR_MAX_TOKENS,
) -> WaveTiming:
    """第三波：君主裁断，跨国并行（§3.3 / §7.1）。

    **Commit 4 的范围限定**：本波复用旧的单领袖管线
    (:func:`app.engine.decision_service.decide_for_country`) 产出官方命令，
    因此君主提示词里还**没有**四份奏报与两条线，``ruling`` 也恒为 ``None``。
    把奏报注入君主视野、解析逐席裁断字段与 ``RULING_REASON``
    并归一为 ``CourtRuling``，是 §5.5 的内容，排在 Commit 5
    (`monarch-ruling-compatibility`)。本波先把**调度与隔离**做正确。

    君主视图仍会按 §6 编译并存入 ``session.views``，供 Commit 5 直接取用；
    编译失败不得阻断裁断，只记日志。

    Args:
        sessions: 已完成前两波的会话列表。
        world: 世界状态。
        memory_store: 跨回合记忆存储（传给旧管线）。
        gateway: 默认网关；``None`` 时君主降级为 HOLD。
        country_gateways: 分国网关覆盖。
        scheduler: 中央调度器。
        changes_by_country: 上回合变化摘要，按国家分组。
        leader_temperature: 君主主调用温度。
        leader_max_tokens: 君主主调用输出上限。
        repair_temperature: 语义修复轮温度。
        repair_max_tokens: 语义修复轮输出上限。

    Returns:
        WaveTiming: 本波时间戳。

    Raises:
        ValueError: 会话重复，或某会话尚未结算咨询线。
    """
    _reject_duplicate_countries(sessions)
    for session in sessions:
        if session.limits is None:
            raise ValueError(
                f"会话 {session.session_id} 尚未结算咨询线，第三波不得开跑"
            )
    scheduler = scheduler or CourtWaveScheduler()
    by_country = {s.country_id: s for s in sessions}
    tasks: list[tuple[str, CourtSeat]] = [
        (s.country_id, CourtSeat.MONARCH) for s in sessions
    ]
    changes = changes_by_country or {}

    def _runner(country_id: str, seat: CourtSeat) -> None:
        session = by_country[country_id]
        gw = (country_gateways or {}).get(country_id, gateway)
        # 君主视图：存档供 Commit 5 使用，编译失败不阻断裁断。
        try:
            session.views[CourtSeat.MONARCH] = compile_court_view(
                seat=CourtSeat.MONARCH,
                facts=session.facts,
                world=world,
                court_state=session.court_state,
                advisory_limits=session.limits,
            )
        except Exception:  # noqa: BLE001 — 视图在本步仅作存档
            log.exception("monarch view compile failed: country=%s", country_id)
        # 朝议裁断波：把四席奏对渲成 [COURT_MEMOS] 段注入君主决策提示词，
        # 令其对四席逐一写 ADOPTED/PARTIAL/REJECTED，再写 RULING_REASON。
        # 此时 session.seat_results 已含前两波四席结果；session.limits 已结算。
        trust_bands = {
            minister_seat: session.views[minister_seat].trust_band
            for minister_seat in MINISTER_SEATS
            if minister_seat in session.views
            and session.views[minister_seat].trust_band
        }
        readback_notes: dict[CourtSeat, str] = {}
        if session.court_state is not None:
            for minister_seat in MINISTER_SEATS:
                seat_state = session.court_state.seats.get(minister_seat)
                if (
                    seat_state is not None
                    and seat_state.last_readback is not None
                    and seat_state.last_readback.summary
                ):
                    readback_notes[minister_seat] = seat_state.last_readback.summary
        # 君主的文明层摘要只能取自**君主视图**（已过可见性切分）；视图编译失败时
        # 退回 ``None``，即不渲这一行——缺就是缺，不能拿大臣的事实包去填御前。
        monarch_view = session.views.get(CourtSeat.MONARCH)
        court_block = render_court_memos_block(
            list(session.seat_results.values()),
            limits=session.limits,
            trust_bands=trust_bands,
            readback_notes=readback_notes,
            civ_tech=getattr(
                getattr(monarch_view, "visible_facts", None), "civ_tech", None
            ),
            civ_grant_rules=getattr(
                getattr(monarch_view, "visible_facts", None),
                "civ_grant_rules",
                None,
            ),
            ledger_summaries=getattr(
                getattr(monarch_view, "visible_facts", None), "ledger_summaries", ()
            ),
            score_facts=getattr(
                getattr(monarch_view, "visible_facts", None), "score_facts", ()
            ),
            projected_food_need=getattr(
                getattr(monarch_view, "visible_facts", None),
                "projected_food_need",
                None,
            ),
        )
        try:
            decision = decide_for_country(
                world=world,
                country_id=country_id,
                turn=session.turn,
                memory_store=memory_store,
                gateway=gw,
                changes_last_turn=tuple(changes.get(country_id, ())),
                leader_temperature=leader_temperature,
                leader_max_tokens=leader_max_tokens,
                repair_temperature=repair_temperature,
                repair_max_tokens=repair_max_tokens,
                court_memos_block=court_block,
            )
            call = decision.agent_call
            command = decision.command
        except Exception as exc:  # noqa: BLE001 — §7.4 一国失败不得拖垮其他国家
            log.exception("monarch seat failed: country=%s", country_id)
            call = _new_seat_agent_call(
                session=session, world=world, seat=CourtSeat.MONARCH, gateway=gw
            )
            call.status = AgentCallStatus.DEGRADED
            call.parse_errors.append(
                f"MONARCH_ORCHESTRATION_ERROR: {type(exc).__name__}: {exc}"
            )
            command = hold_downgrade(
                turn=session.turn,
                country_id=country_id,
                source_agent_call_id=call.id,
            )
        # 旧管线不认识席位字段，在这里补齐朝廷标签。
        call.seat = CourtSeat.MONARCH
        call.wave = CourtWave.RULING
        call.court_session_id = session.session_id
        if call.status is AgentCallStatus.COMPLETED:
            outcome = SeatOutcome.REPAIRED if call.repair_used else SeatOutcome.COMPLETED
        else:
            outcome = SeatOutcome.DEGRADED
        call.seat_outcome = outcome
        session.command = command
        # Commit 5 / §5.5：裁断已由 repair 旁路归一并挂在命令上，
        # 这里转存到会话，供 Commit 8 的朝议纪要与 court-state 读取。
        # 旧链路（未带裁断三行）时 command.court_ruling 为 None，行为与 Commit 4 一致。
        session.ruling = command.court_ruling
        session.seat_results[CourtSeat.MONARCH] = SeatResult(
            seat=CourtSeat.MONARCH,
            memo=None,
            outcome=outcome,
            reason="" if outcome in (SeatOutcome.COMPLETED, SeatOutcome.REPAIRED)
            else "MONARCH_DEGRADED",
            agent_call=call,
        )

    return scheduler.run_wave(wave=CourtWave.RULING, tasks=tasks, runner=_runner)


# --------------------------------------------------------------- 调用预算

# 单次席位调用的提示词 token 粗估（§7.3 / D-116）。
# 并集口径：七段骨架 + 公开全局地图 + 主提示护栏。
# 默认世界 2026-08-19 实测：军务 2359 / 财政 2144 / 外务 2496 / 内政 2404。
# 取 3000，给关系、记忆与战事增长留约 20% 余量。只用于调用量预估，不参与结算。
ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL = 3000


def estimate_court_call_budget(
    *,
    active_country_count: int,
    remaining_turns: int,
    gateway_configured: bool,
    prompt_tokens_per_call: int = ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL,
) -> dict:
    """估算朝廷模式下的调用预算（§7.3）。

    关键区分：**逻辑席位记录**与**网络请求**是两回事。未配置网关时网络请求为 0，
    但仍然每国每回合落盘五条逻辑席位记录（四臣 SICK、君主 DEGRADED/HOLD）。

    Args:
        active_country_count: 未被淨出局的国家数，必须 >= 0。
        remaining_turns: 剩余回合数，必须 >= 0。
        gateway_configured: 是否已配置可用网关。
        prompt_tokens_per_call: 单次调用提示词 token 粗估，必须 >= 0。

    Returns:
        含 ``logical_seat_records_per_turn`` / ``logical_seat_records_total`` /
        ``network_calls_min_per_turn`` / ``network_calls_max_per_turn`` /
        ``network_calls_min_total`` / ``network_calls_max_total`` /
        ``estimated_prompt_tokens`` 的字典。

    Raises:
        ValueError: 任一计数为负。
    """
    if int(active_country_count) < 0:
        raise ValueError(f"active_country_count 不得为负，实为 {active_country_count!r}")
    if int(remaining_turns) < 0:
        raise ValueError(f"remaining_turns 不得为负，实为 {remaining_turns!r}")
    if int(prompt_tokens_per_call) < 0:
        raise ValueError(
            f"prompt_tokens_per_call 不得为负，实为 {prompt_tokens_per_call!r}"
        )
    n = int(active_country_count)
    turns = int(remaining_turns)
    logical_per_turn = LOGICAL_SEAT_RECORDS_PER_COUNTRY * n
    min_per_turn = NETWORK_CALLS_MIN_PER_COUNTRY * n if gateway_configured else 0
    max_per_turn = NETWORK_CALLS_MAX_PER_COUNTRY * n if gateway_configured else 0
    return {
        "logical_seat_records_per_turn": logical_per_turn,
        "logical_seat_records_total": logical_per_turn * turns,
        "network_calls_min_per_turn": min_per_turn,
        "network_calls_max_per_turn": max_per_turn,
        "network_calls_min_total": min_per_turn * turns,
        "network_calls_max_total": max_per_turn * turns,
        "estimated_prompt_tokens": min_per_turn * turns * int(prompt_tokens_per_call),
    }


# --------------------------------------------------------------- 顶层入口


# §7.3 判定「大臣提过这条轴」时要看的自由文本字段（D-179）。
# 只取人话字段：结构化字段（数字、枕举、席位名）里出现轴 ID 是巧合，不是提及。
_MEMO_TEXT_FIELDS: tuple[str, ...] = (
    "stance",
    "assessment",
    "risk_if_ignored",
    "to_monarch",
    "revenue_note",
    "cut_reason",
    "long_term_note",
    "reputation_cost",
)


def _memo_free_text(memo: Optional[CourtMemo]) -> str:
    """把一份奔报里的自由文本拼成一段，供改弦的提及判定用。"""
    if memo is None:
        return ""
    parts: list[str] = []
    for name in _MEMO_TEXT_FIELDS:
        value = getattr(memo, name, None)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    return "\n".join(parts)


def decide_courts_for_all_countries(
    *,
    world: WorldState,
    turn: int,
    memory_store,
    gateway: Optional[LlmGateway] = None,
    country_gateways: Optional[dict[str, LlmGateway]] = None,
    changes_by_country: Optional[dict[str, list[str]]] = None,
    prompt_renderer: SeatPromptRenderer = render_seat_prompt,
    scheduler: Optional[CourtWaveScheduler] = None,
    max_workers: int = 8,
    leader_temperature: Optional[float] = None,
    leader_max_tokens: Optional[int] = None,
    repair_temperature: float = DEFAULT_REPAIR_TEMPERATURE,
    repair_max_tokens: int = DEFAULT_REPAIR_MAX_TOKENS,
    minister_repair_max_tokens: int = 700,
    timings_out: Optional[list[WaveTiming]] = None,
) -> list[CourtSessionResult]:
    """对所有活跃国家跑完三波朝议（§7.1 顶层入口）。

    三波之间是硬屏障：前一波的每一个任务都完成或降级后，后一波才开始。
    席位级失败只困在本席，不会取消同波其他任务，也不会拖垮其他国家。

    Args:
        world: 世界状态。
        turn: 回合号，必须 >= 1。
        memory_store: 跨回合记忆存储。
        gateway: 默认网关；``None`` 时不发网络请求，但仍产出每国五条席位记录。
        country_gateways: 分国网关覆盖（各国随机模型模式）。
        changes_by_country: 上回合变化摘要。
        prompt_renderer: 席位提示词渲染器（缺省为附录 A–D 的正式渲染器；test 可注入 stub 以避开真实提示词）。
        scheduler: 中央调度器；缺省按 ``max_workers`` 新建。
        max_workers: 缺省调度器的线程池大小。
        leader_temperature: 君主主调用温度。
        leader_max_tokens: 君主主调用输出上限。
        repair_temperature: 修复轮温度（大臣与君主共用）。
        repair_max_tokens: 君主语义修复轮输出上限。
        minister_repair_max_tokens: 大臣结构修复轮输出上限。
        timings_out: 可选。传入列表时按波次顺序追加三个 ``WaveTiming``，
            供测试断言屏障与同波重叠。

    Returns:
        按 ``country_id`` 稳定排序的 :class:`CourtSessionResult` 列表；
        每项内部的 ``agent_calls`` 按席位顺序排列（§7.4 稳定入库顺序）。

    Raises:
        ValueError: ``turn`` 小于 1，或某会话未能凑齐五席（编排器契约破坏）。
    """
    if int(turn) < 1:
        raise ValueError(f"turn 必须 >= 1，实为 {turn!r}")
    active_ids = [
        cid for cid in sorted(world.countries.keys()) if world.is_country_active(cid)
    ]
    if not active_ids:
        return []
    sessions = [
        compile_court_session(world=world, country_id=cid, turn=turn)
        for cid in active_ids
    ]
    scheduler = scheduler or CourtWaveScheduler(max_workers=max_workers)

    t1 = run_limit_wave(
        sessions=sessions,
        world=world,
        gateway=gateway,
        country_gateways=country_gateways,
        scheduler=scheduler,
        prompt_renderer=prompt_renderer,
        repair_temperature=repair_temperature,
        repair_max_tokens=minister_repair_max_tokens,
    )
    t2 = run_request_wave(
        sessions=sessions,
        world=world,
        gateway=gateway,
        country_gateways=country_gateways,
        scheduler=scheduler,
        prompt_renderer=prompt_renderer,
        repair_temperature=repair_temperature,
        repair_max_tokens=minister_repair_max_tokens,
    )
    t3 = run_monarch_wave(
        sessions=sessions,
        world=world,
        memory_store=memory_store,
        gateway=gateway,
        country_gateways=country_gateways,
        scheduler=scheduler,
        changes_by_country=changes_by_country,
        leader_temperature=leader_temperature,
        leader_max_tokens=leader_max_tokens,
        repair_temperature=repair_temperature,
        repair_max_tokens=repair_max_tokens,
    )
    if timings_out is not None:
        timings_out.extend([t1, t2, t3])

    # [D-178] §7.4 的改弦调用发生在 DECISION ⑦，那里的钩子参数表里没有网关，
    # 编排器又不得改动；三波跑完后在此把网关与本回合奔报正文寄存给钩子。
    for session in sessions:
        stash_policy_shift_inputs(
            world=world,
            turn=turn,
            country_id=session.country_id,
            gateway=(country_gateways or {}).get(session.country_id, gateway),
            texts_by_seat={
                seat.value: _memo_free_text(session.memo_for(seat))
                for seat in MINISTER_SEATS
            },
        )

    results = [s.to_result() for s in sessions]
    results.sort(key=lambda r: r.country_id)
    return results


__all__ = [
    "COURT_WAVE_ORDER",
    "ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL",
    "LIMIT_WAVE_SEATS",
    "LOGICAL_SEAT_RECORDS_PER_COUNTRY",
    "MINISTER_MAX_TOKENS",
    "MINISTER_TEMPERATURE",
    "NETWORK_CALLS_MAX_PER_COUNTRY",
    "NETWORK_CALLS_MIN_PER_COUNTRY",
    "REQUEST_WAVE_SEATS",
    "RULING_WAVE_SEATS",
    "WAVE_SEATS",
    "CourtSession",
    "CourtSessionResult",
    "CourtWaveScheduler",
    "SeatPromptRenderer",
    "SeatTiming",
    "WaveTiming",
    "compile_court_session",
    "decide_courts_for_all_countries",
    "estimate_court_call_budget",
    "render_seat_prompt_stub",
    "run_limit_wave",
    "run_monarch_wave",
    "run_request_wave",
    "session_id_for",
]

# 三波固定顺序，供测试与日志引用。
COURT_WAVE_ORDER: tuple[CourtWave, ...] = (
    CourtWave.LIMITS,
    CourtWave.REQUESTS,
    CourtWave.RULING,
)
