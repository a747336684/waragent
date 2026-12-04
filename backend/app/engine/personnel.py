"""人事更替与候补选拔（施工文档 §11.1 / §11.2 / §10.3）。

四类更替原因（§11.1）：

- ``LOSS_OF_TRUST``：信任低于 ``trust.dereliction_threshold``；信任更新后立即检查。
- ``TENURE_EXPIRED``：任期达到 ``personnel.tenure_turns_by_seat``；``AFTERMATH`` 末检查。
- ``SUCCESSION``：君主任期到期或显式继承信号。
- ``COUP``：只定义 :class:`PoliticalReplacementSignal` 接口；机制 16 未实现前
  **没有生产方**，本模块不做伪派系算法。

两次检查的时序由 §10.3 固定，且「同一席每回合最多更替一次」：
先发生的更替使旧人的未决预测失效并留审计记录。因此 :meth:`PersonnelService.check_dereliction`
接受 ``already_replaced`` 参数，而不是在服务里藏一份隐式回合状态。

§11.2 末句：人事变化只影响**下一回合**的调用，不得在同回合让新人重跑一遍奏报。
本模块因此不调用任何 LLM，也不重跑朝议。
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Optional, Protocol, Sequence, runtime_checkable

from app.domain.constants import CourtConstants
from app.domain.court import (
    COURT_SEAT_ORDER,
    CourtPerson,
    CourtSeat,
    CourtSeatState,
    CourtState,
    ReplacementReason,
    ReplacementRecord,
)
from app.domain.world import WorldState
from app.engine.trust_policy import void_pending_predictions

log = logging.getLogger("waragent.court")

PERSONNEL_SEED_SALT: str = "court-personnel-v1"
"""候补选拔的硬编码盐。与其他确定性抽样（阿谀奉阵、会议 ID）彻底隔离。"""

VOID_REASON_PREFIX: str = "REPLACED_"
"""因换人而失效的预测，其 ``verdict_reason_code`` 的前缀。"""

WARN_CANDIDATE_POOL_EXHAUSTED: str = "PERSONNEL_CANDIDATE_POOL_EXHAUSTED"
"""候补耗尽的结构化告警码。耗尽时现任留任，禁止凭空生成新人。"""


@dataclass(frozen=True)
class PersonnelWarning:
    """一次可检查的人事降级；不混入更替记录，因为本次并未发生更替。"""

    code: str
    country_id: str
    seat: CourtSeat
    turn: int
    reason: ReplacementReason
    incumbent_person_id: str


@runtime_checkable
class PoliticalReplacementSignal(Protocol):
    """政变 / 显式继承 / 寿命事件的外部信号接口（§11.1）。

    **机制 16 未实现前没有任何生产方**。定义它只是为了把接口边界先立住，
    让将来的派系系统插进来时不用改本模块。不得在本步写任何假派系算法。

    Attributes:
        country_id: 信号针对的国家。
        seat: 要换掉的席位。
        turn: 信号生效的回合。
        reason: 更替原因；只允许 ``COUP`` 或 ``SUCCESSION``。
        detail: 写入日志的人读说明，可为空串。
    """

    country_id: str
    seat: CourtSeat
    turn: int
    reason: ReplacementReason
    detail: str


def candidate_seed(
    *, random_seed: int, turn: int, country_id: str, seat: CourtSeat, outgoing_person_id: str
) -> str:
    """候补选拔的确定性种子（§11.2）。

    施工文档写的是 ``sha256(seed | turn | country | seat | replacement_count)``，
    但 ``replacement_count`` 在冻结的 ``CourtState`` / ``CourtSeatState`` 契约里不存在
    （两者均 ``extra="forbid"``），新增字段属于契约变更。故改用**卸任者的**
    ``person_id`` 作区分量：§10.3 已保证同一席每回合最多换一次，``turn`` 已能区分
    先后两次更替，而 ``person_id`` 比计数器严格更具区分度，且无需改契约。

    Args:
        random_seed: 世界随机种子。
        turn: 当前回合。
        country_id: 国家 ID。
        seat: 席位。
        outgoing_person_id: 卸任者的人物 ID。

    Returns:
        64 位 sha256 十六进制串。

    Raises:
        ValueError: ``country_id`` 或 ``outgoing_person_id`` 为空。
    """
    if not country_id:
        raise ValueError("country_id must not be empty")
    if not outgoing_person_id:
        raise ValueError("outgoing_person_id must not be empty")
    raw = "|".join(
        [
            PERSONNEL_SEED_SALT,
            str(int(random_seed)),
            str(int(turn)),
            country_id,
            seat.value,
            outgoing_person_id,
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def select_candidate(
    pool: Sequence[CourtPerson],
    *,
    seed_hex: str,
    strategy: str,
) -> CourtPerson | None:
    """从候补池里确定性地选一人。

    Args:
        pool: 本席候补池（已排除在任者）。
        seed_hex: :func:`candidate_seed` 的输出。
        strategy: ``personnel.candidate_selection_strategy``；
            ``"first_eligible"`` 取池首位，其余一律按种子取模。

    Returns:
        选中的 :class:`CourtPerson`。

    候补池为空时返回 ``None``。B5 的长局可能合法耗尽有限候补；此时由服务层
    保留现任并产结构化告警，绝不生成「无名官员」。
    """
    if not pool:
        return None
    if strategy == "first_eligible":
        return pool[0]
    return pool[int(seed_hex[:13], 16) % len(pool)]


class PersonnelService:
    """任期、继承、失职三类更替的唯一执行者（§11.1 / §11.2）。"""

    def __init__(self, constants: CourtConstants) -> None:
        """
        Args:
            constants: 朝廷常量；任期与重置信任均取自 ``constants.personnel``，
                失职底线取自 ``constants.trust.dereliction_threshold``。

        Raises:
            ValueError: ``constants`` 为 ``None``。
        """
        if constants is None:
            raise ValueError("PersonnelService requires CourtConstants")
        self._constants = constants
        self._warnings: list[PersonnelWarning] = []

    @property
    def constants(self) -> CourtConstants:
        """只读暴露本服务持有的常量。"""
        return self._constants

    @property
    def warnings(self) -> tuple[PersonnelWarning, ...]:
        """本服务实例观察到的降级，按发生顺序只读返回。"""
        return tuple(self._warnings)

    # ------------------------------------------------------------------ 任期推进
    @staticmethod
    def advance_tenure(court_state: CourtState) -> None:
        """每回合给每席的 ``tenure_turns`` 加一。

        应在本回合的人事检查**之前**调用，否则刚上任的新人会被算成已干了一回合。

        Args:
            court_state: 本国朝廷状态，就地修改。
        """
        for seat in COURT_SEAT_ORDER:
            seat_state = court_state.seats.get(seat)
            if seat_state is not None:
                seat_state.tenure_turns = int(seat_state.tenure_turns) + 1

    # ------------------------------------------------------------------ 检查一：AFTERMATH 末
    def check_tenure_and_succession(
        self,
        *,
        court_state: CourtState,
        world: WorldState,
        turn: int,
        signals: Sequence[PoliticalReplacementSignal] = (),
    ) -> list[ReplacementRecord]:
        """第一次人事检查：任期、老死/继承、显式政变信号（§10.3）。

        Args:
            court_state: 本国朝廷状态，就地修改。
            world: 世界状态；用于取随机种子与同步君主人格镜像。
            turn: 当前回合号。
            signals: 外部政变/继承信号；本步没有生产方，缺省为空。

        Returns:
            本次检查产生的更替记录，按固定席位顺序。

        Raises:
            ValueError: 信号携带不允许的原因，或候补池为空。
        """
        records: list[ReplacementRecord] = []
        forced: dict[CourtSeat, ReplacementReason] = {}
        for sig in signals:
            if sig.country_id != court_state.country_id or int(sig.turn) != int(turn):
                continue
            if sig.reason not in (ReplacementReason.COUP, ReplacementReason.SUCCESSION):
                raise ValueError(
                    f"PoliticalReplacementSignal carries unsupported reason {sig.reason!r}"
                )
            forced[sig.seat] = sig.reason
            log.info(
                "political signal: %s seat=%s reason=%s detail=%s",
                sig.country_id,
                sig.seat.value,
                sig.reason.value,
                sig.detail,
            )

        tenure_by_seat = self._constants.personnel.tenure_turns_by_seat
        for seat in COURT_SEAT_ORDER:
            seat_state = court_state.seats.get(seat)
            if seat_state is None:
                continue
            reason = forced.get(seat)
            if reason is None:
                limit = int(tenure_by_seat[seat])
                if int(seat_state.tenure_turns) < limit:
                    continue
                reason = (
                    ReplacementReason.SUCCESSION
                    if seat is CourtSeat.MONARCH
                    else ReplacementReason.TENURE_EXPIRED
                )
            record = self._replace(
                court_state=court_state,
                world=world,
                seat=seat,
                reason=reason,
                turn=turn,
            )
            if record is not None:
                records.append(record)
        return records

    # ------------------------------------------------------------------ 检查二：信任更新后
    def check_dereliction(
        self,
        *,
        court_state: CourtState,
        world: WorldState,
        turn: int,
        already_replaced: Sequence[ReplacementRecord] = (),
    ) -> list[ReplacementRecord]:
        """第二次人事检查：信任跌破底线即失职（§10.3 / §11.1）。

        Args:
            court_state: 本国朝廷状态，就地修改。
            world: 世界状态。
            turn: 当前回合号。
            already_replaced: 本回合第一次检查已产生的记录；这些席位本回合不再换
                （§10.3：同一席每回合最多更替一次）。

        Returns:
            本次检查产生的更替记录。

        Raises:
            ValueError: 候补池为空。
        """
        done = {r.seat for r in already_replaced}
        threshold = float(self._constants.trust.dereliction_threshold)
        records: list[ReplacementRecord] = []
        for seat in COURT_SEAT_ORDER:
            if seat in done:
                continue
            seat_state = court_state.seats.get(seat)
            if seat_state is None or float(seat_state.trust) >= threshold:
                continue
            record = self._replace(
                court_state=court_state,
                world=world,
                seat=seat,
                reason=ReplacementReason.LOSS_OF_TRUST,
                turn=turn,
            )
            if record is not None:
                records.append(record)
        return records

    # ------------------------------------------------------------------ 共用更替流程
    def _replace(
        self,
        *,
        court_state: CourtState,
        world: WorldState,
        seat: CourtSeat,
        reason: ReplacementReason,
        turn: int,
    ) -> ReplacementRecord | None:
        """执行一次更替，严格按 §11.2 的六件事做完。

        顺序固定：选人 → 失效旧预测 → 重置席位 → 移出候补池 → 镜像君主人格 → 写审计。
        先选人再动状态：候补池为空时保留现任并告警，不能把席位拆到一半。

        Args:
            court_state: 本国朝廷状态，就地修改。
            world: 世界状态。
            seat: 要更替的席位。
            reason: 更替原因。
            turn: 当前回合号。

        Returns:
            本次更替的 :class:`ReplacementRecord`；候补耗尽时为 ``None``。

        Raises:
            ValueError: 席位不存在，或候补不胜任本席。
        """
        seat_state: Optional[CourtSeatState] = court_state.seats.get(seat)
        if seat_state is None:
            raise ValueError(
                f"country {court_state.country_id!r} has no seat {seat.value}"
            )
        outgoing = seat_state.incumbent
        pool = [
            p
            for p in court_state.candidate_pool.get(seat, [])
            if p.person_id != outgoing.person_id
        ]
        if not pool:
            warning = PersonnelWarning(
                code=WARN_CANDIDATE_POOL_EXHAUSTED,
                country_id=court_state.country_id,
                seat=seat,
                turn=int(turn),
                reason=reason,
                incumbent_person_id=outgoing.person_id,
            )
            self._warnings.append(warning)
            log.warning(
                "%s country=%s seat=%s turn=%d reason=%s incumbent=%s; incumbent retained",
                warning.code,
                warning.country_id,
                warning.seat.value,
                warning.turn,
                warning.reason.value,
                warning.incumbent_person_id,
            )
            return None
        seed_hex = candidate_seed(
            random_seed=int(world.simulation.random_seed),
            turn=int(turn),
            country_id=court_state.country_id,
            seat=seat,
            outgoing_person_id=outgoing.person_id,
        )
        incoming = select_candidate(
            pool,
            seed_hex=seed_hex,
            strategy=str(self._constants.personnel.candidate_selection_strategy),
        )
        assert incoming is not None  # ``pool`` 已在上方判非空
        if incoming.eligible_seat is not seat:
            raise ValueError(
                f"candidate {incoming.person_id!r} is eligible for "
                f"{incoming.eligible_seat.value}, not {seat.value}"
            )

        _, invalidated = void_pending_predictions(
            seat_state, turn=turn, reason_code=f"{VOID_REASON_PREFIX}{reason.value}"
        )
        outgoing_tenure = int(seat_state.tenure_turns)
        trust_reset = float(self._constants.personnel.trust_on_replacement)

        seat_state.incumbent = incoming
        seat_state.trust = trust_reset
        seat_state.tenure_turns = 0
        seat_state.private_memories = []
        # 上一回读是旧人的成绩单，新人不能继承；不清的话下回合提示里会出现
        # 「你上回预测错了」这种对新人而言完全不存在的历史（§6.1 只给本席自己的回读）。
        seat_state.last_readback = None

        court_state.candidate_pool[seat] = [
            p for p in pool if p.person_id != incoming.person_id
        ]

        if seat is CourtSeat.MONARCH:
            self._mirror_monarch_persona(world, court_state.country_id, incoming)

        log.info(
            "personnel: %s seat=%s %s -> %s reason=%s voided=%d",
            court_state.country_id,
            seat.value,
            outgoing.person_id,
            incoming.person_id,
            reason.value,
            len(invalidated),
        )
        return ReplacementRecord(
            seat=seat,
            reason=reason,
            turn=int(turn),
            outgoing_person_id=outgoing.person_id,
            incoming_person_id=incoming.person_id,
            outgoing_tenure_turns=outgoing_tenure,
            invalidated_prediction_ids=invalidated,
            trust_after_reset=trust_reset,
        )

    @staticmethod
    def _mirror_monarch_persona(
        world: WorldState, country_id: str, incoming: CourtPerson
    ) -> None:
        """君主更替时同步旧 ``Country.persona`` 兼容镜像（§4.3 / §11.2）。

        Raises:
            ValueError: 新君主没有 ``monarch_persona``（契约上不应发生）。
        """
        if incoming.monarch_persona is None:
            raise ValueError(
                f"incoming monarch {incoming.person_id!r} carries no monarch_persona"
            )
        country = world.countries.get(country_id)
        if country is None:
            log.warning(
                "cannot mirror monarch persona: country %s not in world", country_id
            )
            return
        country.persona = incoming.monarch_persona


__all__ = [
    "PERSONNEL_SEED_SALT",
    "PersonnelWarning",
    "VOID_REASON_PREFIX",
    "WARN_CANDIDATE_POOL_EXHAUSTED",
    "PersonnelService",
    "PoliticalReplacementSignal",
    "candidate_seed",
    "select_candidate",
]
