"""v2.0 五席朝廷：阳奉阴违与「实际执行命令」（施工文档 §9.1 / §9.2 / §9.3）。

本模块把**官方诏令**转成**实际执行命令**，两者永远分开存放（§2.3 不变量）：

* :class:`InsubordinationEngine` **总是**对官方命令做深拷贝并返回
  :class:`ExecutionContext`，即便一个偏移也没有（§9.1 末句）。这样「朝廷说的」
  与「实际做的」总能同时呈现，不会因为“没偏移”而缺一半记录。
* 官方命令对象**从不被就地改写**（§16.2-6：官方 payload 哈希不变）。

三条件缺一不可（§9.2），全部满足才做概率判定：

1. 该席在 :class:`CourtRuling` 中明确为 ``REJECTED``；
2. 该席当前信任低于配置阈值；
3. 该席执念强度高于配置阈值。

确定性（§2.8 / §16.3）：种子由
``sha256(random_seed | turn | country_id | seat | "insubordination-v1")`` 派生，
**禁用 Python 内置** ``hash()``——它跨进程加盐，同一局重放会得到不同结果。

模块边界（§2.7）：只读世界账面与朝廷状态，**不写回世界**、不发事件、不碰持久化。
commitment 的硬合法区间直接复用 ``action_validator.COMMITMENT_RANGES``（它在
``__all__`` 里，是公开契约），不另抄一份会漂移的副本。
"""
from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Mapping

from app.agents.action_validator import COMMITMENT_RANGES
from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.constants import CourtConstants
from app.domain.court import MINISTER_SEATS, CourtSeat, CourtState, DeviationKind
from app.domain.court_memos import CourtMemo
from app.domain.enums import DiplomaticAction, MilitaryAction
from app.domain.execution import (
    NO_APPLICABLE_COMMAND,
    DeferredDomesticEffect,
    DeliveryTone,
    DiplomaticDelivery,
    ExecutionContext,
    ExecutionDeviation,
    ResourceEnvelope,
)
from app.domain.world import WorldState
from app.engine.court_limits import CommandCostEstimator

log = logging.getLogger("waragent.court")

# §9.2：种子串的固定尾缀。改动它等于换一套随机序列，因此带版本号。
INSUBORDINATION_SEED_SALT: str = "insubordination-v1"

# 席位 → 该席只能产生的偏移种类（§9.3 四席四种，一一对应）。
SEAT_DEVIATION_KIND: dict[CourtSeat, DeviationKind] = {
    CourtSeat.WAR_MINISTER: DeviationKind.WAR_OVERCOMMIT,
    CourtSeat.FINANCE_MINISTER: DeviationKind.FINANCE_UNDERFUND,
    CourtSeat.FOREIGN_MINISTER: DeviationKind.FOREIGN_SOFTEN,
    CourtSeat.INTERIOR_MINISTER: DeviationKind.INTERIOR_UNDERMOBILIZE,
}

# 不携带目标国的外交动作：没有收件方就无所谓「语气软化」。
_TARGETLESS_DIPLOMATIC_ACTIONS: frozenset[DiplomaticAction] = frozenset(
    {DiplomaticAction.NONE}
)


def deviation_seed(
    *, random_seed: int, turn: int, country_id: str, seat: CourtSeat
) -> str:
    """派生一次偏移判定的确定性种子（施工文档 §9.2）。

    串联顺序逐字照抄施工文档：
    ``sha256(simulation.random_seed | turn | country_id | seat | "insubordination-v1")``。

    输入：局随机种子、回合号、国家 id、席位。
    输出：64 位十六进制 sha256 摘要字符串。
    异常：ValueError —— ``country_id`` 为空串。
    """
    if not country_id:
        raise ValueError("country_id must not be empty")
    material = "|".join(
        (
            str(random_seed),
            str(turn),
            country_id,
            seat.value,
            INSUBORDINATION_SEED_SALT,
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def roll_from_seed(seed_hex: str) -> float:
    """把种子摘要折成 ``[0, 1)`` 区间内的确定性点数。

    取前 13 位十六进制（52 位）除以 ``16 ** 13``：52 位在 IEEE-754 双精度的
    尾数范围内，不会因舍入而在不同平台上得到不同结果。

    输入：:func:`deviation_seed` 产出的十六进制串。
    输出：``0.0 <= roll < 1.0`` 的浮点数。
    异常：ValueError —— 入参不是合法的十六进制串或长度不足 13。
    """
    if len(seed_hex) < 13:
        raise ValueError(f"seed digest is too short: {seed_hex!r}")
    try:
        raw = int(seed_hex[:13], 16)
    except ValueError as exc:
        raise ValueError(f"seed digest is not hexadecimal: {seed_hex!r}") from exc
    return raw / float(16**13)


class _Workspace:
    """四个适配器共享的可变工作副本。

    适配器不直接碰官方命令，只改这份副本；全部跑完后才冻结成
    :class:`ExecutionContext`。这样「状态变更集中在契约定义的位置」得以成立。
    """

    def __init__(self, command: TurnCommandSet, envelope: ResourceEnvelope) -> None:
        self.command = command
        self.envelope = envelope
        self.delivery: dict[str, DiplomaticDelivery] = {}
        self.deferred: list[DeferredDomesticEffect] = []


class WarDeviationAdapter:
    """军务偏移：把一条已有军事命令的 commitment 上调一档（施工文档 §9.3）。

    硬约束：**不新增动作、不换目标**，只动 commitment，且夹在
    ``action_validator.COMMITMENT_RANGES`` 的旧硬合法区间内。

    [自行决断 D-61] 只对 ``COMMITMENT_RANGES`` 里的三个作战动作
    （PROBE / ASSAULT / BREAKTHROUGH）生效，**不碰 MOBILIZE**。MOBILIZE 虽然也收
    commitment，但那是征召比例、属内政的车道（INTERIOR_UNDERMOBILIZE）；两席去抢
    同一个槽位会让「军务加码」与「内政少征」在同一回合互相抵消，痕迹也无法归因。
    """

    seat = CourtSeat.WAR_MINISTER
    kind = DeviationKind.WAR_OVERCOMMIT

    def __init__(self, step: float) -> None:
        self._step = float(step)

    def apply(self, work: _Workspace) -> tuple[bool, str, str, str]:
        """尝试上调一条命令的 commitment。

        输入：共享工作副本。
        输出：``(applied, reason_code, before, after)``。
        异常：无（无可作用的命令不是错误，记 ``NO_APPLICABLE_COMMAND``）。
        """
        slots = list(work.command.military)
        for index, mil in enumerate(slots):
            legal_range = COMMITMENT_RANGES.get(mil.action)
            if legal_range is None:
                continue
            low, high = legal_range
            current = mil.commitment if mil.commitment is not None else low
            raised = min(high, round(current + self._step, 6))
            if raised <= current:
                continue
            slots[index] = mil.model_copy(update={"commitment": raised})
            work.command = work.command.model_copy(update={"military": slots})
            return (
                True,
                self.kind.value,
                f"{mil.action.value}.commitment={current}",
                f"{mil.action.value}.commitment={raised}",
            )
        return (False, NO_APPLICABLE_COMMAND, "", "")


class FinanceDeviationAdapter:
    """财政偏移：不改命令，只把直接军费拨付降一档（施工文档 §9.3）。

    未拨的钱**仍留在国库**：本适配器只降低 ``gold_allocated``，不动
    ``gold_available``，也不把财政意见变成 validator 的硬墙。
    """

    seat = CourtSeat.FINANCE_MINISTER
    kind = DeviationKind.FINANCE_UNDERFUND

    def __init__(self, step_down: float) -> None:
        self._step_down = float(step_down)

    def apply(self, work: _Workspace) -> tuple[bool, str, str, str]:
        """把本回合已分配的金钱降一档。

        输入：共享工作副本。
        输出：``(applied, reason_code, before, after)``。
        异常：无。
        """
        before = work.envelope.gold_allocated
        if before <= 0.0:
            return (False, NO_APPLICABLE_COMMAND, "", "")
        after = round(before * (1.0 - self._step_down), 6)
        if after >= before:
            return (False, NO_APPLICABLE_COMMAND, "", "")
        work.envelope = work.envelope.model_copy(update={"gold_allocated": after})
        return (
            True,
            self.kind.value,
            f"gold_allocated={before}",
            f"gold_allocated={after}",
        )


class ForeignDeviationAdapter:
    """外务偏移：保留动作与目标，只把语气标为软化（施工文档 §9.3）。

    **不用关键词重写外交文案**，也不直接把对方回复改成拒绝；只附一个
    ``acceptance_penalty``，由收件国下回合自行权衡。
    """

    seat = CourtSeat.FOREIGN_MINISTER
    kind = DeviationKind.FOREIGN_SOFTEN

    def __init__(self, penalty: float) -> None:
        self._penalty = float(penalty)

    def apply(self, work: _Workspace) -> tuple[bool, str, str, str]:
        """给每一封有收件国的照会附上软化语气。

        输入：共享工作副本。
        输出：``(applied, reason_code, before, after)``。
        异常：无。
        """
        targets = [
            dip.target_country_id
            for dip in work.command.diplomatic
            if dip.action not in _TARGETLESS_DIPLOMATIC_ACTIONS
            and dip.target_country_id
        ]
        # 去重但保持命令顺序，保证同种子重放逐字节一致。
        ordered: list[str] = []
        for target in targets:
            if target not in ordered:
                ordered.append(target)
        if not ordered:
            return (False, NO_APPLICABLE_COMMAND, "", "")
        for target in ordered:
            work.delivery[target] = DiplomaticDelivery(
                target_country_id=target,
                delivery_tone=DeliveryTone.SOFTENED,
                acceptance_penalty=self._penalty,
            )
        joined = ",".join(ordered)
        return (
            True,
            self.kind.value,
            f"tone=NORMAL targets={joined}",
            f"tone=SOFTENED penalty={self._penalty} targets={joined}",
        )


class InteriorDeviationAdapter:
    """内政偏移：只在已有 ``MOBILIZE`` 上少征（施工文档 §9.3）。

    未完成的征召量记成 :class:`DeferredDomesticEffect`，下回合 ``UPKEEP`` 才生效。
    **无动员命令时不凭空制造国内事件**，只记 ``NO_APPLICABLE_COMMAND``。
    """

    seat = CourtSeat.INTERIOR_MINISTER
    kind = DeviationKind.INTERIOR_UNDERMOBILIZE

    def __init__(
        self,
        *,
        undermobilize_ratio: float,
        deferred_stability_cost: float,
        manpower_available: int,
        mobilize_ratio_min: float,
        mobilize_ratio_max: float,
        mobilize_ratio_default: float,
    ) -> None:
        self._ratio = float(undermobilize_ratio)
        self._deferred_stability_cost = float(deferred_stability_cost)
        self._manpower_available = int(manpower_available)
        self._min = float(mobilize_ratio_min)
        self._max = float(mobilize_ratio_max)
        self._default = float(mobilize_ratio_default)

    def apply(self, work: _Workspace) -> tuple[bool, str, str, str]:
        """降低一条 ``MOBILIZE`` 的实际征召比例并记下欠账。

        输入：共享工作副本。
        输出：``(applied, reason_code, before, after)``。
        异常：无。
        """
        slots = list(work.command.military)
        for index, mil in enumerate(slots):
            if mil.action is not MilitaryAction.MOBILIZE:
                continue
            raw = mil.commitment if mil.commitment is not None else self._default
            current = max(self._min, min(self._max, float(raw)))
            lowered = max(self._min, round(current * (1.0 - self._ratio), 6))
            if lowered >= current:
                continue
            shortfall = max(
                0,
                int(math.ceil(self._manpower_available * current))
                - int(math.ceil(self._manpower_available * lowered)),
            )
            slots[index] = mil.model_copy(update={"commitment": lowered})
            work.command = work.command.model_copy(update={"military": slots})
            work.deferred.append(
                DeferredDomesticEffect(
                    effect_id=(
                        f"dde:{work.command.country_id}:t{work.command.turn}"
                        f":{self.kind.value}"
                    ),
                    country_id=work.command.country_id,
                    apply_on_turn=work.command.turn + 1,
                    shortfall_manpower=shortfall,
                    stability_cost=self._deferred_stability_cost,
                    source_seat=self.seat,
                    reason_code=self.kind.value,
                )
            )
            return (
                True,
                self.kind.value,
                f"MOBILIZE.commitment={current}",
                f"MOBILIZE.commitment={lowered} shortfall={shortfall}",
            )
        return (False, NO_APPLICABLE_COMMAND, "", "")


class InsubordinationEngine:
    """从官方诏令产出实际执行命令（施工文档 §9.1 / §9.2 / §9.3）。

    无论是否发生偏移，:meth:`build_context` 总会返回一份完整的
    :class:`ExecutionContext`；没有朝廷状态（兼容模式）时它与官方命令等值，
    这正是§15 Commit 6 DoD「关闭 feature flag 时执行结果与基线一致」的实现保证。
    """

    def __init__(self, constants: CourtConstants | None) -> None:
        """构造引擎。

        输入：朝廷常量；为 ``None`` 时引擎退化为「永不偏移」（§2.9：数值缺失
        不得由引擎编造默认值，因此宁可不做也不猜）。
        输出：无。
        异常：无。
        """
        self._constants = constants
        self._estimator = CommandCostEstimator()

    def build_context(
        self,
        *,
        command: TurnCommandSet,
        world: WorldState,
        court_state: CourtState | None = None,
        validated_memos: Mapping[CourtSeat, CourtMemo] | None = None,
    ) -> ExecutionContext:
        """把一份官方命令转成实际执行上下文。

        输入：
            command: 官方诏令；**不会被修改**。
            world: UPKEEP 之后、执行之前的世界状态。
            court_state: 本国朝廷；省略时从 ``world.courts`` 取。取不到则不偏移。
            validated_memos: 本回合已验证的四臣奏报；D-210 的唯一正式载体。

        输出：:class:`ExecutionContext`，包含实际命令、资源信封、外交送达表、
        延期内政欠账与偏移痕迹。

        异常：
            ValueError: ``command`` 或 ``world`` 为 ``None``，或命令的国家不在世界里。
        """
        if command is None:
            raise ValueError("command must not be None")
        if world is None:
            raise ValueError("world must not be None")
        country = world.countries.get(command.country_id)
        if country is None:
            raise ValueError(
                f"country {command.country_id!r} is not in the world"
            )

        # §9.1：总是深拷贝，官方命令对象不受任何影响。
        work = _Workspace(
            command=command.model_copy(deep=True),
            envelope=self._build_envelope(command, world),
        )

        deviations: list[ExecutionDeviation] = []
        court = court_state if court_state is not None else world.courts.get(
            command.country_id
        )
        if self._constants is not None and court is not None:
            rejected = set(command.rejected_seats)
            # 按 MINISTER_SEATS 的固定顺序逐席判定，保证重放顺序一致。
            for seat in MINISTER_SEATS:
                deviation = self._evaluate_seat(
                    seat=seat,
                    rejected=rejected,
                    court=court,
                    world=world,
                    country=country,
                    work=work,
                )
                if deviation is not None:
                    deviations.append(deviation)

        return ExecutionContext(
            official_command_id=command.source_agent_call_id,
            effective_command=work.command,
            resource_envelope=work.envelope,
            diplomatic_delivery=dict(work.delivery),
            deferred_domestic_effects=tuple(work.deferred),
            deviations=tuple(deviations),
            validated_memos=dict(validated_memos or {}),
        )

    def _build_envelope(
        self, command: TurnCommandSet, world: WorldState
    ) -> ResourceEnvelope:
        """按真实库存与命令预估占用搭一份资源信封。

        分配量一律夹在库存以内：越过大臣的线只留痕（§8.2），越过库存才是真的
        不可能，后者由 :class:`ResourceEnvelope` 的校验器兵底。
        """
        country = world.countries[command.country_id]
        cost = self._estimator.estimate(command, world)
        gold_available = float(country.treasury)
        manpower_available = int(country.manpower_available)
        food_available = float(country.food_stock)
        return ResourceEnvelope(
            gold_available=gold_available,
            gold_allocated=min(cost.gold, gold_available),
            manpower_available=manpower_available,
            manpower_allocated=min(cost.manpower, manpower_available),
            food_available=food_available,
            food_allocated=min(cost.food, food_available),
        )

    def _evaluate_seat(
        self,
        *,
        seat: CourtSeat,
        rejected: set[CourtSeat],
        court: CourtState,
        world: WorldState,
        country: object,
        work: _Workspace,
    ) -> ExecutionDeviation | None:
        """对单席跑一遍三条件 + 概率判定（施工文档 §9.2）。

        返回 ``None`` 表示三条件未全部满足，本席根本没有进入概率判定。

        [自行决断 D-62] 只有**过了三条件门槛、真的掷了骰子**的席位才写痕迹。
        否则每国每回合旱涝四条全 ``triggered=False`` 的空记录，纪要第四段会被噪声
        淡掉，数据库也白白膨胀。「掷了没中」与「根本没掷」因此可分辨：前者有一条
        ``triggered=False`` 的记录并带着 ``rng_roll``，后者没有记录。
        """
        if seat not in rejected:
            return None
        seat_state = court.seats.get(seat)
        if seat_state is None:
            return None

        thresholds = self._constants.insubordination
        if seat_state.trust >= thresholds.low_trust_threshold:
            return None
        obsession = seat_state.incumbent.persona.obsession_strength
        if obsession <= thresholds.high_obsession_threshold:
            return None

        seed = deviation_seed(
            random_seed=world.simulation.random_seed,
            turn=work.command.turn,
            country_id=work.command.country_id,
            seat=seat,
        )
        roll = roll_from_seed(seed)
        kind = SEAT_DEVIATION_KIND[seat]
        if roll >= thresholds.probability:
            return ExecutionDeviation(
                seat=seat,
                kind=kind,
                triggered=False,
                applied=False,
                reason_code="",
                rng_seed=seed,
                rng_roll=roll,
            )

        adapter = self._adapter_for(seat, world, country)
        applied, reason_code, before, after = adapter.apply(work)
        return ExecutionDeviation(
            seat=seat,
            kind=kind,
            triggered=True,
            applied=applied,
            reason_code=reason_code,
            before=before,
            after=after,
            rng_seed=seed,
            rng_roll=roll,
        )

    def _adapter_for(self, seat: CourtSeat, world: WorldState, country: object):
        """按席位选适配器（施工文档 §9.3 四席四适配器）。"""
        deviation = self._constants.deviation
        if seat is CourtSeat.WAR_MINISTER:
            return WarDeviationAdapter(deviation.war_commitment_step)
        if seat is CourtSeat.FINANCE_MINISTER:
            return FinanceDeviationAdapter(deviation.finance_allocation_step_down)
        if seat is CourtSeat.FOREIGN_MINISTER:
            return ForeignDeviationAdapter(deviation.foreign_acceptance_penalty)
        if seat is CourtSeat.INTERIOR_MINISTER:
            mc = world.military_constants
            return InteriorDeviationAdapter(
                undermobilize_ratio=deviation.interior_undermobilize_ratio,
                deferred_stability_cost=deviation.interior_deferred_stability_cost,
                manpower_available=int(country.manpower_available),
                mobilize_ratio_min=mc.mobilize_ratio_min,
                mobilize_ratio_max=mc.mobilize_ratio_max,
                mobilize_ratio_default=mc.mobilize_ratio_default,
            )
        raise ValueError(f"seat {seat.value} has no deviation adapter")


__all__ = [
    "INSUBORDINATION_SEED_SALT",
    "SEAT_DEVIATION_KIND",
    "FinanceDeviationAdapter",
    "ForeignDeviationAdapter",
    "InsubordinationEngine",
    "InteriorDeviationAdapter",
    "WarDeviationAdapter",
    "deviation_seed",
    "roll_from_seed",
]
