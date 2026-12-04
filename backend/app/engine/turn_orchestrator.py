"""TurnOrchestrator：单事务推进一个回合，幂等且阶段顺序硬编码（施工文档 3.2.2 / 3.3.2）。

Step 12 集成补齐：
- DECISION 阶段现接入真实 Agent 决策管线（decision_service.decide_all_countries）。
  为避免在写事务内持有 LLM 网络调用，本阶段在一个短读事务中完成幂等检查+快照加载后，
  在事务外运行决策，再在另一个写事务中持久化命令/AgentCall/事件/快照。
  同一 sim_id 的 advance() 全程由 threading.Lock 串行化，因此拆分为两个事务不会引入竞态。
- gateway=None（未显式传入）时，兼容旧行为：DECISION 直接降级为全国 HOLD（不发生网络调用），
  用于现有测试与 bootstrap-only 场景。生产调用方（app.api.turns）应显式传入从
  Settings 构造的真实 LlmGateway。
- 单国决策失败（超时/解析/验证失败）降级为 HOLD，不阻塞其他国家或整回合。
- 回合结束后将本回合新事件写入进程内 MemoryStore（按 sim_id 缓存，与现有进程内锁设计一致，
  未接持久化表，将在后续步骤补齐）。
"""
from __future__ import annotations

import copy
import logging
import threading
import uuid
from datetime import datetime, timezone
from typing import Callable, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.agents.llm_gateway import LlmGateway
from app.agents.memories import MemoryStore
from app.agents.runtime_config import build_country_gateways, get_runtime_config
from app.domain.commands import TurnCommandSet
from app.domain.court import COURT_SEAT_ORDER, SeatOutcome
from app.domain.enums import AgentCallStatus, EventDomain, SimulationStatus, TurnPhase
from app.domain.events import AgentCall, DomainEvent, EventVisibility, Snapshot
from app.domain.execution import ExecutionContext
from app.domain.modifiers import turn_modifiers
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine import combat as combat_engine, diplomacy as diplomacy_engine, economy, hexwar as hexwar_engine, mobilization as mobilization_engine, elimination as elimination_engine, occupation as occupation_engine, peace as peace_engine, politics as politics_engine
from app.engine.civ_court_hooks import (
    initialize_court_civ_state,
    maybe_run_policy_shift,
    preview_court_upkeep_hook,
    run_court_aftermath_hook,
    run_court_upkeep_hook,
)
from app.engine.civ_world_hooks import (
    advance_construction,
    apply_cell_taxation,
    apply_civ_allocation,
    apply_population_turn,
    apply_trade_turn,
    apply_war_damage,
)
from app.engine.court_decision_service import (
    ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL,
    decide_courts_for_all_countries,
    estimate_court_call_budget,
)
from app.engine.court_limits import (
    CommandCostEstimator,
    LimitComparisonService,
    measure_actual_cost,
    snapshot_resources,
)
from app.engine.decision_service import changes_by_country, decide_all_countries
from app.engine.deferred_effects import apply_deferred_domestic_effects
from app.engine.insubordination import InsubordinationEngine
from app.engine.errors import TurnAlreadyRunning, TurnConflict, TurnTransactionError
from app.engine.court_minutes import build_court_minute
from app.engine.memory_bridge import (
    record_seat_readback_memories,
    record_turn_memories,
)
from app.engine.personnel import PersonnelService
from app.engine.prediction_evaluator import PredictionEvaluator, build_predictions
from app.engine.registry_bootstrap import bootstrap_registries
from app.engine.trust_policy import TrustPolicy, register_predictions
from app.persistence.database import Database
from app.persistence.repositories import (
    AgentCallRepo,
    CommandRepo,
    CourtMinuteRepo,
    EventRepo,
    ExecutedCommandRepo,
    IdempotencyRepo,
    SimulationRepo,
    SnapshotRepo,
    TurnRepo,
)
from app.persistence.snapshots import dump_world, load_world
from app.api._god_events import apply_god_events, peek_god_events, pop_god_events
from app.scenarios.loader import Scenario


# §11.26 裁定：允许库中存在多个 simulation，但同一时刻只允许一个模拟处于结算中。
# 全局并发 4 是进程级 LLM 并发上限，全部分配给当前正在推进的那一个模拟，
# 不在多模拟间切分；第二个模拟在有回合执行中时调 advance → TurnAlreadyRunning（HTTP 423）。
# 为模块级单例，不随 TurnOrchestrator 实例变化（api 层可能每请求构造一个 orchestrator）。
_GLOBAL_TURN_SLOT = threading.Lock()
_GLOBAL_SLOT_MUTEX = threading.Lock()
_GLOBAL_SLOT_HOLDER: Optional[str] = None


def global_turn_slot_holder() -> Optional[str]:
    """返回当前持有全局结算槽的 sim_id（无则 None）。仅供测试与诊断使用。"""
    with _GLOBAL_SLOT_MUTEX:
        return _GLOBAL_SLOT_HOLDER


class TurnResult(BaseModel):
    """POST /turns/advance 的返回载荷（契约 3.3.1）。"""

    model_config = ConfigDict(extra="forbid")

    turn: int = Field(ge=0)
    phase_results: dict[str, int]  # phase name -> events emitted this phase
    events_count: int = Field(ge=0)
    # —— LLM 透明度（新增）：不得静默降级。前端据此提示“本回合未真正调用 LLM”。
    llm_enabled: bool = True
    llm_calls_ok: int = Field(default=0, ge=0)
    llm_calls_degraded: int = Field(default=0, ge=0)
    degraded_countries: list[str] = Field(default_factory=list)
    llm_errors: list[str] = Field(default_factory=list)
    # —— §14.1 朝议统计：全部带默认值，旧幂等载荷仍能通过 extra="forbid" 校验。
    court_calls_ok: int = Field(default=0, ge=0)
    court_calls_sick: int = Field(default=0, ge=0)
    court_repairs: int = Field(default=0, ge=0)


class TurnOrchestrator:
    """回合调度器。契约：单事务、幂等、阶段不得并行。

    - `_sim_locks` 为进程内互斥锁；同一 sim_id 同时只可一个推进。
    - 不支持跨进程；需要也无需（预期单进程）。
    - `gateway`：可选。为 None 时 DECISION 阶段直接全国降级 HOLD（不发网络请求）。
    """

    def __init__(
        self,
        db: Database,
        gateway: Optional[LlmGateway] = None,
        publisher: Optional[Callable[[str, str, dict], None]] = None,
    ) -> None:
        self._db = db
        self._gateway = gateway
        # publisher: 可选 SSE 发布回调 (sim_id, event_type, payload)。
        # 采用依赖注入而非 import app.api，保持 engine 层不依赖 FastAPI/api（全局施工原则）。
        self._publisher = publisher
        self._sim_locks: dict[str, threading.Lock] = {}
        self._locks_mutex = threading.Lock()
        self._memory_stores: dict[str, MemoryStore] = {}
        self._memory_mutex = threading.Lock()

    def _get_lock(self, sim_id: str) -> threading.Lock:
        with self._locks_mutex:
            lock = self._sim_locks.get(sim_id)
            if lock is None:
                lock = threading.Lock()
                self._sim_locks[sim_id] = lock
            return lock

    def _get_memory_store(self, sim_id: str) -> MemoryStore:
        with self._memory_mutex:
            store = self._memory_stores.get(sim_id)
            if store is None:
                store = MemoryStore()
                self._memory_stores[sim_id] = store
            return store

    def has_gateway(self) -> bool:
        return self._gateway is not None

    def _country_gateways(
        self, country_ids: list[str], world: WorldState
    ) -> dict[str, LlmGateway]:
        """“各国随机分配模型”开启时，逐国构造网关。

        默认（fixed 模式）返回空字典，完全保持旧行为，也不会覆盖单测注入的替身网关。
        种子取本局 random_seed，因此同一局每回合的分配稳定不变，且可复现。
        """
        if self._gateway is None:
            return {}
        try:
            cfg = get_runtime_config()
            if (cfg.model_assignment_mode or "fixed").strip().lower() != "random":
                return {}
            return build_country_gateways(
                country_ids, seed=world.simulation.random_seed
            )
        except Exception:  # noqa: BLE001 — 分配失败不得阻断回合，回退到全局网关
            log.exception("per-country model assignment failed; falling back")
            return {}

    # ---------------------------------------------------------------- SSE 推送
    # §11.28：phase_index 为 0~9，严格对应 TurnPhase 的十个阶段顺序。
    _PHASE_INDEX = {p.value: i for i, p in enumerate(TurnPhase)}

    def _flush_publications(self, pending: list[tuple[str, str, dict]]) -> None:
        """事务提交后统一推送缓冲的 SSE 事件。

        推送失败绕不得影响已提交的回合结果，因此逐条捕获异常并记录日志。
        """
        if self._publisher is None:
            return
        for sim_id, event_type, payload in pending:
            try:
                self._publisher(sim_id, event_type, payload)
            except Exception:  # noqa: BLE001 — SSE 推送失败不得影响回合
                logging.getLogger("waragent.sse").warning(
                    "SSE publish failed for %s/%s", sim_id, event_type, exc_info=True
                )

    def _publish_failure(
        self, sim_id: str, turn: int, error_code: str, message: str
    ) -> None:
        """立即推送 simulation.failed（§11.28：不含堆栈与密钥）。"""
        self._flush_publications([(
            sim_id,
            "simulation.failed",
            {
                "simulation_id": sim_id,
                "turn": turn,
                "error_code": error_code,
                "message": message,
            },
        )])

    def estimate_call_budget(self, sim_id: str) -> dict:
        """运行前预估本 sim 剩余回合的 LLM 调用数（仅估算，不写入任何状态）。

        - 每国每回合至少 1 次 LEADER 调用；若失败且有 gateway，最多再 1 次 REPAIR 调用。
        - 若未配置 gateway，预估为 0（全国降级，不发生网络调用）。
        """
        with self._db.transaction() as tx:
            snap = SnapshotRepo.load_latest(tx, sim_id)
        if snap is None:
            raise TurnTransactionError(f"no snapshot for simulation {sim_id!r}")
        world = load_world(snap.payload_json)
        country_count = len(world.countries)
        active_count = sum(1 for cid in world.countries if world.is_country_active(cid))
        remaining_turns = max(0, world.simulation.max_turns - world.simulation.current_turn)
        court_enabled = bool(getattr(world, "court_enabled", False))
        court = estimate_court_call_budget(
            active_country_count=active_count,
            remaining_turns=remaining_turns,
            gateway_configured=self._gateway is not None,
        )
        if self._gateway is None:
            logical_per_turn = (
                court["logical_seat_records_per_turn"] if court_enabled else active_count
            )
            return {
                "gateway_configured": False,
                "court_enabled": court_enabled,
                "country_count": country_count,
                "active_country_count": active_count,
                "remaining_turns": remaining_turns,
                "min_calls_per_turn": 0,
                "max_calls_per_turn": 0,
                "min_calls_total": 0,
                "max_calls_total": 0,
                # §7.3：无网关时网络请求为 0，但逻辑席位记录照旧落盘。
                "logical_seat_records_per_turn": logical_per_turn,
                "logical_seat_records_total": logical_per_turn * remaining_turns,
                "network_calls_min_per_turn": 0,
                "network_calls_max_per_turn": 0,
                "network_calls_min_total": 0,
                "network_calls_max_total": 0,
                "estimated_prompt_tokens": 0,
            }
        min_per_turn = country_count
        max_per_turn = country_count * 2  # 1 LEADER + 最多 1 REPAIR
        if court_enabled:
            # 五席模式：每国最少 5 次（四臣 + 君主），最多 10 次。
            min_per_turn = court["network_calls_min_per_turn"]
            max_per_turn = court["network_calls_max_per_turn"]
        logical_per_turn = (
            court["logical_seat_records_per_turn"] if court_enabled else active_count
        )
        return {
            "gateway_configured": True,
            "court_enabled": court_enabled,
            "country_count": country_count,
            "active_country_count": active_count,
            "remaining_turns": remaining_turns,
            "min_calls_per_turn": min_per_turn,
            "max_calls_per_turn": max_per_turn,
            "min_calls_total": min_per_turn * remaining_turns,
            "max_calls_total": max_per_turn * remaining_turns,
            "logical_seat_records_per_turn": logical_per_turn,
            "logical_seat_records_total": logical_per_turn * remaining_turns,
            "network_calls_min_per_turn": min_per_turn,
            "network_calls_max_per_turn": max_per_turn,
            "network_calls_min_total": min_per_turn * remaining_turns,
            "network_calls_max_total": max_per_turn * remaining_turns,
            "estimated_prompt_tokens": (
                court["estimated_prompt_tokens"]
                if court_enabled
                else min_per_turn * remaining_turns * ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL
            ),
        }

    # ------------------------------------------------------------------ bootstrap
    def bootstrap(
        self,
        scenario: Scenario,
        random_seed: Optional[int] = None,
        max_turns: int = 50,
    ) -> Simulation:
        """从已校验的 Scenario 创建模拟，写入回合 0 快照。均在单一事务内完成。"""
        sim = Simulation(
            id=uuid.uuid4().hex,
            scenario_id=scenario.scenario_id,
            status=SimulationStatus.CREATED,
            current_turn=0,
            max_turns=max_turns,
            random_seed=random_seed if random_seed is not None else scenario.random_seed,
            created_at=datetime.now(timezone.utc),
        )
        world = WorldState.from_scenario(sim, scenario)
        with self._db.transaction() as tx:
            SimulationRepo.save(tx, sim)
            SnapshotRepo.save(
                tx,
                Snapshot(
                    simulation_id=sim.id,
                    turn=0,
                    payload_json=dump_world(world),
                    created_at=datetime.now(timezone.utc),
                ),
            )
            TurnRepo.save(tx, sim.id, 0)
        return sim

    # ------------------------------------------------------------------ advance
    def advance(
        self,
        sim_id: str,
        expected_turn: int,
        idempotency_key: str,
    ) -> TurnResult:
        """推进一个回合。同一 sim 内阶段硬编码，幂等键同值直接返回首次结果。

        Raises:
            TurnAlreadyRunning: 本进程内已有任何模拟的回合在结算中（§11.26 全局单槽）。
            TurnConflict: expected_turn 与 current_turn 不一致。
            TurnTransactionError: 回合事务不可恢复地失败。
        """
        global _GLOBAL_SLOT_HOLDER
        # §11.26：进程级全局单槽 —— 任意两个模拟也不得同时结算。
        if not _GLOBAL_TURN_SLOT.acquire(blocking=False):
            with _GLOBAL_SLOT_MUTEX:
                holder = _GLOBAL_SLOT_HOLDER
            raise TurnAlreadyRunning(holder or sim_id)
        with _GLOBAL_SLOT_MUTEX:
            _GLOBAL_SLOT_HOLDER = sim_id
        try:
            # 同 sim 重入保护（全局槽已足够串行化，此锁保留作为显式契约）。
            lock = self._get_lock(sim_id)
            if not lock.acquire(blocking=False):
                raise TurnAlreadyRunning(sim_id)
            try:
                return self._advance_locked(sim_id, expected_turn, idempotency_key)
            finally:
                lock.release()
        finally:
            with _GLOBAL_SLOT_MUTEX:
                _GLOBAL_SLOT_HOLDER = None
            _GLOBAL_TURN_SLOT.release()

    def _advance_locked(
        self, sim_id: str, expected_turn: int, idempotency_key: str
    ) -> TurnResult:
        # SSE 推送缓冲：回合成功提交后才 flush，回滚的回合不推送任何事件。
        pending: list[tuple[str, str, dict]] = []
        try:
            # ---- 阶段 A：短读事务 —— 幂等检查 + 加载快照。不在此处写任何数据，
            # 以便在下一阶段进行可能耗时的 LLM 网络调用时不占用写事务。
            # 同一 sim_id 的 advance() 全程由 self._get_lock 串行化，因此两阶段之间
            # 不会有其他写入者修改这个 sim 的状态。
            with self._db.transaction() as tx:
                existing = IdempotencyRepo.find(tx, sim_id, idempotency_key)
                if existing is not None:
                    _, response_json = existing
                    return TurnResult.model_validate_json(response_json)

                snap = SnapshotRepo.load_latest(tx, sim_id)
                if snap is None:
                    raise TurnTransactionError(
                        f"no snapshot for simulation {sim_id!r}"
                    )
                world = load_world(snap.payload_json)
                # snapshots have no row version; turn + canonical payload form a stable
                # compare-and-swap identity for the short read / long decision split.
                snapshot_turn = snap.turn
                snapshot_payload_json = snap.payload_json

                if expected_turn != world.simulation.current_turn:
                    raise TurnConflict(
                        expected=expected_turn,
                        actual=world.simulation.current_turn,
                    )

                new_turn = world.simulation.current_turn + 1
                if new_turn > world.simulation.max_turns:
                    raise TurnTransactionError(
                        f"simulation {sim_id!r} already reached max_turns"
                    )

                prior_events: list[DomainEvent] = []
                if new_turn > 1:
                    prior_events = list(EventRepo.list_by_turn(tx, sim_id, new_turn - 1))
                # Read scheduled inputs without consuming them.  Stage C will re-read
                # and compare before commit so a decision never acts on stale inputs.
                scheduled_god_events = peek_god_events(tx, sim_id, new_turn)

            # ---- 阶段 B：DECISION —— 在事务外运行，可含真实/模拟 LLM 网络调用。
            # §3.2 / G1: decisions must see exactly the state that will exist after
            # scheduled events and UPKEEP, while the authoritative snapshot stays
            # untouched until the short write transaction below.
            world_for_decisions = copy.deepcopy(world)
            apply_god_events(scheduled_god_events, world_for_decisions.countries)
            # §5.6/A0：大臣必须看到「欠账已经兑现」之后的世界。决策副本与下方权威
            # 世界跑同一个前置步骤，否则朝议读到的稳定度会比结算结果高一截。
            world_for_decisions, _decision_deferred_events = (
                apply_deferred_domestic_effects(world_for_decisions, new_turn)
            )
            # D-220：决策副本镜像完整 UPKEEP，避免文明事实慢一回合。
            bootstrap_registries()
            initialize_court_civ_state(world_for_decisions, new_turn)
            turn_modifiers(world_for_decisions, new_turn)
            for _decision_civ_hook in (
                apply_population_turn,
                apply_cell_taxation,
                apply_trade_turn,
                advance_construction,
            ):
                _decision_civ_hook(world_for_decisions, new_turn, seq_start=0)
            world_for_decisions, _decision_upkeep_events = economy.apply_upkeep(
                world_for_decisions,
                new_turn,
                seq_start=0,
                prior_events=prior_events,
            )
            preview_court_upkeep_hook(world_for_decisions, new_turn)
            country_ids = sorted(world_for_decisions.countries.keys())
            memory_store = self._get_memory_store(sim_id)
            cbc = changes_by_country(prior_events, country_ids)
            if getattr(world, "court_enabled", False):
                # §7.1：court_enabled 为真时路由到三波朝议；旧入口原封不动保留。
                # 每国产出一份官方命令 + 恰好五条逻辑席位调用记录。
                court_results = decide_courts_for_all_countries(
                    world=world_for_decisions,
                    turn=new_turn,
                    memory_store=memory_store,
                    gateway=self._gateway,
                    changes_by_country=cbc,
                    country_gateways=self._country_gateways(country_ids, world_for_decisions),
                )
                commands = [r.command for r in court_results]
                agent_calls = [ac for r in court_results for ac in r.agent_calls]
                # §8.2：两条咨询线随朝议产出，用于稍后的越线比对。
                court_limits_by_country = {
                    r.country_id: r.limits for r in court_results
                }
                # §10.1/§12.1：预测登记与纪要都要用到整份会话结果。
                court_sessions = {r.country_id: r for r in court_results}
            else:
                decisions = decide_all_countries(
                    world=world_for_decisions,
                    turn=new_turn,
                    memory_store=memory_store,
                    gateway=self._gateway,
                    changes_by_country=cbc,
                    country_gateways=self._country_gateways(country_ids, world_for_decisions),
                )
                commands = [d.command for d in decisions]
                agent_calls = [d.agent_call for d in decisions]
                # 旧路径无朝议，也就没有咨询线；线报告随之为空。
                court_limits_by_country = {}
                court_sessions = {}

            # DECISION 诊断汇总：哪些国家降级、为何降级。
            degraded_countries = [
                ac.country_id
                for ac in agent_calls
                if ac.status is not AgentCallStatus.COMPLETED
            ]
            llm_errors: list[str] = []
            for ac in agent_calls:
                for err in ac.parse_errors:
                    text = f"{ac.country_id}: {err}"
                    if text not in llm_errors:
                        llm_errors.append(text)
            llm_errors = llm_errors[:10]

            # ---- 阶段 C：写事务 —— 先再确认输入，再持久化命令/AgentCall，
            # 运行其余阶段，最后写事件与快照。
            with self._db.transaction() as tx:
                recheck = SnapshotRepo.load_latest(tx, sim_id)
                if recheck is None:
                    raise TurnTransactionError(
                        f"no snapshot for simulation {sim_id!r} during commit"
                    )
                if recheck.turn != snapshot_turn:
                    raise TurnConflict(expected=snapshot_turn, actual=recheck.turn)
                if recheck.payload_json != snapshot_payload_json:
                    raise TurnTransactionError(
                        "latest snapshot payload changed while decisions were in flight; retry"
                    )

                CommandRepo.save_batch(tx, sim_id, commands)
                AgentCallRepo.save_batch(tx, agent_calls)

                phase_results: dict[str, int] = {}
                events_all: list[DomainEvent] = []
                seq = 0

                pending.append((
                    sim_id,
                    "turn.started",
                    {
                        "simulation_id": sim_id,
                        "turn": new_turn,
                        "status": world.simulation.status.value,
                    },
                ))

                def pub_phase(name: str) -> None:
                    """缓冲一条 turn.phase_changed（§11.28 载荷字段）。"""
                    pending.append((
                        sim_id,
                        "turn.phase_changed",
                        {
                            "simulation_id": sim_id,
                            "turn": new_turn,
                            "phase": name,
                            "phase_index": self._PHASE_INDEX[name],
                        },
                    ))

                # Consume exactly the inputs read in Stage A.  If an event was inserted
                # while an LLM was deciding, rollback and retry instead of committing a
                # decision that never saw it.
                _god_evs = pop_god_events(tx, sim_id, new_turn)
                if _god_evs != scheduled_god_events:
                    raise TurnTransactionError(
                        "scheduled god events changed while decisions were in flight; retry"
                    )
                _god_log = apply_god_events(_god_evs, world.countries)
                phase_results["GOD_EVENTS"] = len(_god_evs)

                # UPKEEP
                pub_phase("UPKEEP")
                # §5.6/A0：上一回合欠下的内政代价在 UPKEEP **最前**兑现，早于税收
                # 与人口结算——先掉稳定度、再按新稳定度征税，欠账才真的有代价。
                world, deferred_events = apply_deferred_domestic_effects(
                    world, new_turn, seq_start=seq,
                )
                events_all.extend(deferred_events)
                seq += len(deferred_events)
                # §〇 UPKEEP ①：采集修正栈，一回合一次、全相复用。
                # bootstrap_registries() 必须紧贴其前一行：采集只认已登记的 provider，
                # 少这一行会静默采到空修正集而不是报错。两个调用都是幂等的。
                # 采集结果落进 domain/modifiers 的按回合缓存——钩子签名已冻结、
                # 本文件 A1 之后也对双方冻结，A2 至 A5 只能从那里取。
                bootstrap_registries()
                # 首回合建账先于修正项采集，ERA/POLICY 从第一回合即生效。
                initialize_court_civ_state(world, new_turn)
                phase_results["CIV_MODIFIERS"] = len(turn_modifiers(world, new_turn))
                # §〇 UPKEEP ②③④⑤：人口 → 税收 → 贸易 → 建设。A1 全是空桩，
                # ruleset_id == "" 时一律返回空列表（§4.3），旧路径逐字节不变。
                # 排在 economy.apply_upkeep 之前：A2 的逐格聚合必须在同一回合内
                # 被 v1 经济读到，排在其后会让区域聚合永远慢一个回合。
                civ_upkeep_events: list[DomainEvent] = []
                for _civ_hook in (
                    apply_population_turn,
                    apply_cell_taxation,
                    apply_trade_turn,
                    advance_construction,
                ):
                    _hook_events = _civ_hook(world, new_turn, seq_start=seq)
                    civ_upkeep_events.extend(_hook_events)
                    events_all.extend(_hook_events)
                    seq += len(_hook_events)
                world, up_events = economy.apply_upkeep(world, new_turn, seq_start=seq, prior_events=prior_events)
                events_all.extend(up_events)
                seq += len(up_events)
                # §〇 UPKEEP ⑥：朝廷钩子（B 的空桩：科技、时代、冷却、账目衰减），
                # 排在世界层四步之后——科技与时代推进靠的是本回合已结算完的产出。
                run_court_upkeep_hook(world, new_turn)
                phase_results["UPKEEP"] = (
                    len(deferred_events) + len(civ_upkeep_events) + len(up_events)
                )

                # OBSERVATION：已在阶段 A 完成（加载 prior_events）。
                # DECISION / VALIDATION：已在阶段 B 完成（decide_all_countries 内部包含
                # state_compiler/prompt_builder/llm_gateway/response_parser/action_validator/repair）。
                pub_phase("OBSERVATION")
                pub_phase("DECISION")
                for _ac in agent_calls:
                    pending.append((
                        sim_id,
                        "agent.status_changed",
                        {
                            "simulation_id": sim_id,
                            "turn": new_turn,
                            "country_id": _ac.country_id,
                            "status": _ac.status.value,
                            "repair_used": bool(_ac.repair_used),
                            "degraded": _ac.status is not AgentCallStatus.COMPLETED,
                        },
                    ))
                pub_phase("VALIDATION")
                phase_results["OBSERVATION"] = 0
                phase_results["DECISION"] = len(agent_calls)
                phase_results["VALIDATION"] = sum(
                    1 for c in commands if not c.degraded
                )

                # ---- §9.2/§9.4：官方命令 → 实际命令（阳奉阴违）
                # 官方命令已在本事务开头冻结入库（§2 不变量：命令冻结后不覆写）；
                # 执行阶段一律走 effective_command。court_enabled=false 或缺
                # CourtConstants 时零偏移，effective_command 与官方命令逐字节相同。
                _insub = InsubordinationEngine(getattr(world, "court_constants", None))
                _estimator = CommandCostEstimator()
                _comparator = LimitComparisonService()
                _courts = getattr(world, "courts", None) or {}
                exec_contexts: dict[str, ExecutionContext] = {}
                line_reports = {}
                before_snap = {}
                for _cmd in commands:
                    _cid = _cmd.country_id
                    # B5 合流契约 D-210：CourtSessionResult 已保存四臣的 typed memo；
                    # 在此一次性移入 ExecutionContext，随后随 executed command 落盘。
                    # 称病席的 memo 为 None，不补默认奏报，也不建第二份隐藏缓存。
                    _session = court_sessions.get(_cid)
                    _validated_memos = {
                        _seat: _seat_result.memo
                        for _seat, _seat_result in (
                            getattr(_session, "seat_results", None) or {}
                        ).items()
                        if _seat_result.memo is not None
                    }
                    exec_contexts[_cid] = _insub.build_context(
                        command=_cmd,
                        world=world,
                        court_state=_courts.get(_cid),
                        validated_memos=_validated_memos,
                    )
                    before_snap[_cid] = snapshot_resources(world, _cid)
                    _lim = court_limits_by_country.get(_cid)
                    if _lim is not None:
                        line_reports[_cid] = _comparator.compare(
                            _estimator.estimate(
                                exec_contexts[_cid].effective_command, world,
                            ),
                            _lim,
                        )
                # §9.4：每个生效偏移发一条结构化领域事件，关联官方/实际命令与席位。
                for _cid in sorted(exec_contexts.keys()):
                    _ctx = exec_contexts[_cid]
                    for _dev in _ctx.deviations:
                        if not _dev.applied:
                            continue
                        events_all.append(DomainEvent(
                            simulation_id=sim_id, turn=new_turn, sequence=seq,
                            phase=TurnPhase.VALIDATION, domain=EventDomain.DOMESTIC,
                            type="court.deviation_applied",
                            actor_country_ids=[_cid], subject_ids=[_cid],
                            description=(
                                f"{_cid} {_dev.seat.value} 阳奉阴违："
                                f"{_dev.before} → {_dev.after}"
                            ),
                            numeric_impact={
                                "seat": _dev.seat.value,
                                "kind": _dev.kind.value,
                                "reason_code": _dev.reason_code,
                                "official_command_id": _ctx.official_command_id,
                                "effective_command_id": (
                                    f"{sim_id}:{new_turn}:{_cid}"
                                ),
                                "before": _dev.before,
                                "after": _dev.after,
                                "rng_roll": _dev.rng_roll,
                            },
                            visibility=EventVisibility.restricted([_cid]),
                        ))
                        seq += 1

                # §5.6/A0 [自行决断 D-118]：把本回合产出的内政欠账排进世界状态。
                # insubordination 只把欠账放进 ExecutionContext，从没人写回
                # world.deferred_domestic_effects；缺这一步，上面的兑现点永远无账可付。
                # 按 country_id 字典序入队以保证重放确定性；effect_id 去重使同一
                # 回合重试不会把同一笔欠账排两次。不按 reason_code 分支。
                _known_effect_ids = {
                    _e.effect_id for _e in world.deferred_domestic_effects
                }
                for _cid in sorted(exec_contexts.keys()):
                    for _eff in exec_contexts[_cid].deferred_domestic_effects:
                        if _eff.effect_id in _known_effect_ids:
                            continue
                        world.deferred_domestic_effects.append(_eff)
                        _known_effect_ids.add(_eff.effect_id)

                # §〇 DECISION 三波之后：先 A 的拨付落盘，再 B 的国策改弦（⑦）。
                # 这是冻结契约 §4.4 的铁律，且必须是这个方向：拨付读本回合的君主裁断，
                # 而国策改弦改变下一回合的修正栈；反排会让本回合的拨付提前吃到
                # 下回合的国策。两个循环故意分开写而不是合成一个——分开才能保证
                # 「所有国家的拨付」都早于「任何一次国策改弦」，合成一个循环只能
                # 保证同一国内部的先后。
                for _cid in sorted(exec_contexts.keys()):
                    _alloc_events = apply_civ_allocation(
                        world, exec_contexts[_cid], seq_start=seq,
                    )
                    events_all.extend(_alloc_events)
                    seq += len(_alloc_events)
                for _cid in sorted(exec_contexts.keys()):
                    maybe_run_policy_shift(world, exec_contexts[_cid])

                # §3.1：阳奉阴违自成一个阶段，夹在 VALIDATION 与 DIPLOMACY 之间。
                pub_phase("INSUBORDINATION")
                phase_results["INSUBORDINATION"] = sum(
                    1
                    for _ctx in exec_contexts.values()
                    for _dev in _ctx.deviations
                    if _dev.applied
                )

                # §10.1/§10.3：裁断已知，此时登记本回合的结构化预测。
                # court_enabled=false 或缺 CourtConstants 时整段跳过，旧路径零影响。
                _court_constants = getattr(world, "court_constants", None)
                if _court_constants is not None:
                    for _cid in sorted(court_sessions.keys()):
                        _cstate = _courts.get(_cid)
                        if _cstate is None:
                            continue
                        _sess = court_sessions[_cid]
                        register_predictions(_cstate, build_predictions(
                            memos={
                                _s: _r.memo
                                for _s, _r in _sess.seat_results.items()
                            },
                            ruling=_sess.ruling,
                            world=world,
                            country_id=_cid,
                            turn=new_turn,
                            constants=_court_constants,
                        ))

                # DIPLOMACY（Step 6 Package E）
                cmd_map = {
                    cid: ctx.effective_command for cid, ctx in exec_contexts.items()
                }
                pub_phase("DIPLOMACY")
                world, dip_events = diplomacy_engine.apply_diplomacy(
                    world, new_turn, cmd_map, seq_start=seq,
                    execution_context=exec_contexts,
                )
                events_all.extend(dip_events)
                phase_results["DIPLOMACY"] = len(dip_events)
                seq += len(dip_events)

                # MOBILIZATION（Step 7 Package F）
                # prior_events 用于 11.12：RAID_SUPPLY 判定突袭方上一回合是否已侦察。
                pub_phase("MOBILIZATION")
                world, mob_events = mobilization_engine.apply_mobilization(
                    world, new_turn, cmd_map, seq_start=seq,
                    prior_events=prior_events,
                    execution_context=exec_contexts,
                )
                events_all.extend(mob_events)
                phase_results["MOBILIZATION"] = len(mob_events)
                seq += len(mob_events)

                # COMBAT（Step 7 Package F）
                # 传入上一回合事件（RECON / RAID_SUPPLY / 已交火回读）与本回合 UPKEEP 事件
                # （economy.fiscal_crisis → 本回合补给上限折扣，施工文档 11.10 步 6）。
                pub_phase("COMBAT")
                if getattr(world, "hex_warfare", False):
                    # §27 第 3 步：格层逐格战斗（战斗结果只翻转单个格子的控制权）
                    world, cmb_events, battles = hexwar_engine.apply_hex_combat(
                        world, new_turn, cmd_map,
                        prior_events=[*prior_events, *up_events], seq_start=seq,
                        execution_context=exec_contexts,
                    )
                else:
                    world, cmb_events, battles = combat_engine.apply_combat(
                        world, new_turn, cmd_map,
                        prior_events=[*prior_events, *up_events], seq_start=seq,
                        execution_context=exec_contexts,
                    )
                events_all.extend(cmb_events)
                phase_results["COMBAT"] = len(cmb_events)
                # §11.28：战斗事件载荷不含倍率与伤亡明细，前端另拉详情。
                for _b in battles:
                    pending.append((
                        sim_id,
                        "battle.resolved",
                        {
                            "battle_id": _b.id,
                            "turn": new_turn,
                            "front_id": _b.front_id,
                            "target_region_id": _b.target_region_id,
                            "outcome": _b.outcome.value,
                            "control_changed": bool(_b.control_changed),
                        },
                    ))
                seq += len(cmb_events)

                # §8.2：执行完毕后量出「实际」口径，与「预计」并存于同一份报告。
                # 机器值来自真实存量差额，不是把预计值抄一遍。
                for _cid in sorted(exec_contexts.keys()):
                    _rep = line_reports.get(_cid)
                    if _rep is None:
                        continue
                    _actual = measure_actual_cost(
                        country_id=_cid, turn=new_turn,
                        before=before_snap[_cid],
                        after=snapshot_resources(world, _cid),
                    )
                    line_reports[_cid] = _comparator.compare_actual(
                        _rep, _actual, court_limits_by_country[_cid],
                    )
                # §9.4 + D-10：实际命令与官方命令分开存，同一写事务内落盘。
                ExecutedCommandRepo.save_batch(
                    tx, sim_id, [exec_contexts[k] for k in sorted(exec_contexts)],
                )

                # AFTERMATH 阶段（Step 8 Package G）：occupation → politics → peace
                pub_phase("AFTERMATH")
                cur_events_for_aftermath: list[DomainEvent] = list(events_all)
                # §〇 AFTERMATH ①：战损（人口死伤与逸散 → 被占格产出折损 → 设施损毁）。A3 填。
                # 排在 occupation 之前：占领结算要看到已经被打残的人口与设施，
                # 反排会让本回合刚打掉的人口按完好状态参与占领判定。
                war_dmg_events = apply_war_damage(world, new_turn, seq_start=seq)
                events_all.extend(war_dmg_events)
                seq += len(war_dmg_events)
                cur_events_for_aftermath.extend(war_dmg_events)
                world, occ_events, _resistance = occupation_engine.apply_occupation(
                    world, new_turn, seq_start=seq,
                )
                events_all.extend(occ_events)
                seq += len(occ_events)
                cur_events_for_aftermath.extend(occ_events)
                world, pol_events = politics_engine.apply_politics(
                    world, new_turn, seq_start=seq,
                    cur_events=cur_events_for_aftermath,
                    prior_events=prior_events,
                )
                events_all.extend(pol_events)
                seq += len(pol_events)
                cur_events_for_aftermath.extend(pol_events)
                world, pce_events = peace_engine.apply_peace(
                    world, new_turn, seq_start=seq,
                    cur_events=cur_events_for_aftermath,
                )
                events_all.extend(pce_events)
                seq += len(pce_events)
                # 出局判定放在 AFTERMATH 最末：必须等战斗、占领、和谈都落定，
                # 否则一个在本回合先丢光、再通过和谈拿回土地的国家会被误判。
                world, elim_events = elimination_engine.apply_elimination(
                    world, new_turn, seq_start=seq,
                )
                events_all.extend(elim_events)
                seq += len(elim_events)
                # §〇 AFTERMATH ②：朝廷钩子（B 的空桩），排在世界层战损之后——
                # 先有人口与设施的实际损失，才能判定这笔仇该记多重。
                run_court_aftermath_hook(world, new_turn)
                phase_results["AFTERMATH"] = (
                    len(war_dmg_events)
                    + len(occ_events) + len(pol_events) + len(pce_events) + len(elim_events)
                )
                # ---- §10.3 第一次人事检查：AFTERMATH 末查任期 / 老死继承 / 显式政变信号。
                # 预测必须在结算完毕之后判（世界已定型），换人必须在判定之后（否则新人替旧人背锅）。
                verdicts_by_country: dict[str, list] = {}
                replacements_by_country: dict[str, list] = {}
                if _court_constants is not None and court_sessions:
                    _evaluator = PredictionEvaluator(_court_constants)
                    _personnel = PersonnelService(_court_constants)
                    for _cid in sorted(court_sessions.keys()):
                        _cstate = _courts.get(_cid)
                        if _cstate is None:
                            continue
                        _pending = [
                            _p
                            for _s in COURT_SEAT_ORDER
                            for _p in _cstate.seats[_s].pending_predictions
                        ]
                        verdicts_by_country[_cid] = _evaluator.evaluate(
                            predictions=_pending,
                            world=world,
                            country_id=_cid,
                            turn=new_turn,
                            events=events_all,
                            effective_command=cmd_map.get(_cid),
                        )
                        _personnel.advance_tenure(_cstate)
                        replacements_by_country[_cid] = (
                            _personnel.check_tenure_and_succession(
                                court_state=_cstate, world=world, turn=new_turn,
                            )
                        )

                # ---- §10.3 NARRATION 开头：信任 → 回读 → 私有记忆 → 失职人事 → 纪要
                pub_phase("NARRATION")
                court_minutes: list = []
                if _court_constants is not None and court_sessions:
                    _trust = TrustPolicy(_court_constants)
                    _personnel2 = PersonnelService(_court_constants)
                    for _cid in sorted(court_sessions.keys()):
                        _cstate = _courts.get(_cid)
                        if _cstate is None:
                            continue
                        _sess = court_sessions[_cid]
                        _applied = _trust.apply(
                            court_state=_cstate,
                            verdicts=verdicts_by_country.get(_cid, []),
                            turn=new_turn,
                            country_id=_cid,
                        )
                        _reps = list(replacements_by_country.get(_cid, []))
                        record_seat_readback_memories(
                            _cstate,
                            _applied.readbacks,
                            turn=new_turn,
                            skip_seats=[_r.seat for _r in _reps],
                        )
                        # 信任更新后立即查失职；同一席本回合已换过的不再换（§10.3）。
                        _reps.extend(_personnel2.check_dereliction(
                            court_state=_cstate,
                            world=world,
                            turn=new_turn,
                            already_replaced=_reps,
                        ))
                        replacements_by_country[_cid] = _reps
                        _ctx = exec_contexts.get(_cid)
                        if _ctx is not None:
                            court_minutes.append(build_court_minute(
                                simulation_id=sim_id,
                                country_id=_cid,
                                turn=new_turn,
                                session_id=_sess.session_id,
                                seat_results=_sess.seat_results,
                                limits=_sess.limits,
                                ruling=_sess.ruling,
                                official_command_id=_ctx.official_command_id,
                                line_report=line_reports.get(_cid),
                                deviations=_ctx.deviations,
                                readbacks=_applied.readbacks,
                                replacements=_reps,
                            ))
                # §13.3：纪要与世界状态同一写事务；SSE 只在提交成功后发。
                if court_minutes:
                    CourtMinuteRepo.save_batch(tx, court_minutes)
                    for _m in court_minutes:
                        pending.append((
                            sim_id,
                            "court.minute_created",
                            {
                                "turn": _m.turn,
                                "country_id": _m.country_id,
                                "minute_id": _m.id,
                            },
                        ))
                phase_results["NARRATION"] = len(court_minutes)

                # —— SNAPSHOT：更新模拟状态，写事件 + 快照 + turns
                pub_phase("SNAPSHOT")
                world.simulation.current_turn = new_turn
                if new_turn >= world.simulation.max_turns:
                    world.simulation.status = SimulationStatus.COMPLETED
                elif world.simulation.status is SimulationStatus.CREATED:
                    world.simulation.status = SimulationStatus.RUNNING

                EventRepo.save_batch(tx, events_all)
                # §11.28 领域事件新增载荷；视角过滤由 SSE 订阅端（api/stream.py）完成。
                for _ev in events_all:
                    pending.append((
                        sim_id,
                        "event.created",
                        {
                            "event_id": _ev.id,
                            "turn": _ev.turn,
                            "domain": _ev.domain.value,
                            "type": _ev.type,
                            "actor_country_ids": list(_ev.actor_country_ids),
                            "description": _ev.description,
                        },
                    ))
                SnapshotRepo.save(
                    tx,
                    Snapshot(
                        simulation_id=sim_id,
                        turn=new_turn,
                        payload_json=dump_world(world),
                        created_at=datetime.now(timezone.utc),
                    ),
                )
                TurnRepo.save(tx, sim_id, new_turn)
                SimulationRepo.save(tx, world.simulation)
                phase_results["SNAPSHOT"] = 1

                _seat_calls = [_ac for _ac in agent_calls if _ac.seat is not None]
                result = TurnResult(
                    turn=new_turn,
                    phase_results=phase_results,
                    events_count=len(events_all),
                    llm_enabled=self._gateway is not None,
                    llm_calls_ok=len(agent_calls) - len(degraded_countries),
                    llm_calls_degraded=len(degraded_countries),
                    degraded_countries=degraded_countries,
                    llm_errors=llm_errors,
                    court_calls_ok=sum(
                        1 for _ac in _seat_calls
                        if _ac.seat_outcome is SeatOutcome.COMPLETED
                    ),
                    court_calls_sick=sum(
                        1 for _ac in _seat_calls
                        if _ac.seat_outcome is SeatOutcome.SICK
                    ),
                    court_repairs=sum(
                        1 for _ac in _seat_calls
                        if _ac.seat_outcome is SeatOutcome.REPAIRED
                    ),
                )
                IdempotencyRepo.save(
                    tx, sim_id, idempotency_key, new_turn, result.model_dump_json()
                )
                pending.append((
                    sim_id,
                    "turn.completed",
                    {
                        "simulation_id": sim_id,
                        "turn": new_turn,
                        "status": world.simulation.status.value,
                    },
                ))
            # 回合记忆写回：MemoryStore 是进程内对象，不参与 SQLite 事务，
            # 因此必须在事务提交后才写；否则回滚的回合会留下幻象记忆，
            # 并在下回合经 changes_by_country / top_for_decision 进入提示词（Defect-DD）。
            record_turn_memories(memory_store, events_all, set(world.countries.keys()))

            # 事务已提交后才推送：回滚的回合不得推送幻象事件（单事务契约）。
            self._flush_publications(pending)
            return result
        except (TurnConflict, TurnAlreadyRunning):
            # 409 / 423 属于调用方冲突，不是模拟失败，不推送 simulation.failed。
            raise
        except TurnTransactionError as exc:
            self._publish_failure(
                sim_id, expected_turn + 1, "TURN_TRANSACTION_ERROR", str(exc)
            )
            raise
        except Exception as exc:  # noqa: BLE001 — 不静默吞掉：包装为 TurnTransactionError
            self._publish_failure(
                sim_id, expected_turn + 1, type(exc).__name__, str(exc)
            )
            raise TurnTransactionError(
                f"advance failed for simulation {sim_id!r}: {exc!r}", cause=exc
            ) from exc
