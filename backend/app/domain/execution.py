"""v2.0 五席朝廷：执行层数据契约（施工文档 §8 / §9 / §5.4）。

本模块只承载**执行阶段**的纯数据结构，不含任何引擎逻辑：

* §8「大臣之言是线不是墙」——大臣给出的额度是 :class:`AdvisoryLine` 上的一条
  「线」，越线只产生 :class:`LineBreach` 痕迹，**不会**进入
  ``action_validator.validate()`` 把动作打回（§2.3 不变量）。
* §9「官方命令 / 实际执行分离」——:class:`ExecutionContext` 同时持有官方命令的
  id 与被偏离改写后的 ``effective_command``，两者不得合并（§2.2 不变量）。
* §9.3「偏离必须可复算」——:class:`ExecutionDeviation` 记录 ``rng_seed`` 与
  ``rng_roll``，同一状态重放得到同一结果（§2.8 确定性）。

模块边界：本文件只依赖 ``commands`` / ``court`` / ``court_memos``，不依赖
``world``、引擎与持久化层。
"""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.commands import TurnCommandSet
from app.domain.court import CourtSeat, DeviationKind
from app.domain.court_memos import CourtMemo, LimitSource

# §9.2：某个偏离种类在本回合找不到可作用的命令时，reason_code 用这个常量，
# 而不是留空字符串——留空会让「没触发」与「触发了但无处可落」在痕迹里混为一谈。
NO_APPLICABLE_COMMAND: str = "NO_APPLICABLE_COMMAND"


class _ExecBase(BaseModel):
    """执行层模型基类：拒绝未知字段，赋值时同样校验。"""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class DeliveryTone(str, Enum):
    """外交照会的送达语气（施工文档 §9.3 FOREIGN_SOFTEN）。"""

    NORMAL = "NORMAL"
    SOFTENED = "SOFTENED"


class LineStatus(str, Enum):
    """某条额度线的比对结果（施工文档 §8.2）。

    ``UNKNOWN`` 表示该席位本回合没有给出可用额度（SICK 或降级），此时
    **不得**伪造 0 当作阈值，见 :meth:`LineBreach._unknown_carries_no_fake_zero`。
    """

    WITHIN = "WITHIN"
    OVER = "OVER"
    UNKNOWN = "UNKNOWN"


class AdvisoryLine(str, Enum):
    """可被比对的五条额度线（施工文档 §8.1）。

    财政给三条（金/人力/粮），内政给两条（可动员人力、稳定度代价）。
    军务与外务只提请求，不设线，因此不在本枚举内。
    """

    FINANCE_GOLD = "FINANCE_GOLD"
    FINANCE_MANPOWER = "FINANCE_MANPOWER"
    FINANCE_FOOD = "FINANCE_FOOD"
    INTERIOR_MANPOWER = "INTERIOR_MANPOWER"
    INTERIOR_STABILITY = "INTERIOR_STABILITY"


class LineBreach(_ExecBase):
    """一条额度线的比对痕迹（施工文档 §8.2）。

    ``machine_value`` 是引擎算出的真实占用，``threshold`` 是大臣给的线。
    ``delta`` 只有在 ``status`` 为 ``OVER`` 时才是正数；``WITHIN`` 记 0。
    """

    line: AdvisoryLine
    status: LineStatus
    machine_value: float
    threshold: float | None = None
    threshold_source: LimitSource = LimitSource.UNKNOWN
    delta: float = 0.0
    # 越线由哪些动作造成，便于前端把线与具体命令对上。
    action_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _unknown_carries_no_fake_zero(self) -> "LineBreach":
        """§8.2：额度未知时不得把阈值伪造成 0。

        Returns:
            校验通过的自身实例。

        Raises:
            ValueError: ``UNKNOWN`` 却带了阈值，或已知状态缺阈值，
                或 ``OVER``/``WITHIN`` 的 ``delta`` 与状态自相矛盾。
        """
        if self.status is LineStatus.UNKNOWN:
            if self.threshold is not None:
                raise ValueError(
                    f"line {self.line.value} is UNKNOWN but carries threshold "
                    f"{self.threshold!r}; an unknown limit must not be faked"
                )
            if self.threshold_source is not LimitSource.UNKNOWN:
                raise ValueError(
                    f"line {self.line.value} is UNKNOWN but threshold_source is "
                    f"{self.threshold_source.value}"
                )
            if self.delta != 0.0:
                raise ValueError(
                    f"line {self.line.value} is UNKNOWN but delta={self.delta}"
                )
            return self

        if self.threshold is None:
            raise ValueError(
                f"line {self.line.value} is {self.status.value} but has no threshold"
            )
        if self.status is LineStatus.WITHIN and self.delta != 0.0:
            raise ValueError(
                f"line {self.line.value} is WITHIN but delta={self.delta} (must be 0)"
            )
        if self.status is LineStatus.OVER and self.delta <= 0.0:
            raise ValueError(
                f"line {self.line.value} is OVER but delta={self.delta} (must be > 0)"
            )
        return self


class AdvisoryLineReport(_ExecBase):
    """一国一回合的额度线比对报告（施工文档 §8.2）。

    ``projected`` 是裁定当时按命令预估的占用，``actual`` 是回合结算后的真实占用。
    两份都要留，因为「预估没越线但实际越了」本身就是要展示给玩家的信息。
    """

    country_id: str = Field(min_length=1)
    turn: int = Field(ge=1)
    projected: tuple[LineBreach, ...] = ()
    actual: tuple[LineBreach, ...] = ()


class ResourceEnvelope(_ExecBase):
    """本回合可动用的资源与已分配量（施工文档 §8.3）。

    ``*_available`` 是真实库存（机器真值），``*_allocated`` 是本回合命令占用。
    注意：这里的上限是**库存**，不是大臣给的线——越过大臣的线只留痕，越过库存
    才是真的不可能，见 :meth:`_allocation_within_stock`。
    """

    gold_available: float = Field(ge=0.0)
    gold_allocated: float = Field(default=0.0, ge=0.0)
    manpower_available: int = Field(ge=0)
    manpower_allocated: int = Field(default=0, ge=0)
    food_available: float = Field(ge=0.0)
    food_allocated: float = Field(default=0.0, ge=0.0)

    @model_validator(mode="after")
    def _allocation_within_stock(self) -> "ResourceEnvelope":
        """分配量不得超过库存。

        Returns:
            校验通过的自身实例。

        Raises:
            ValueError: 任一资源的已分配量超过了可用库存。
        """
        for name, allocated, available in (
            ("gold", self.gold_allocated, self.gold_available),
            ("manpower", self.manpower_allocated, self.manpower_available),
            ("food", self.food_allocated, self.food_available),
        ):
            if allocated > available:
                raise ValueError(
                    f"{name}_allocated={allocated} exceeds "
                    f"{name}_available={available}"
                )
        return self


class DiplomaticDelivery(_ExecBase):
    """一封外交照会的实际送达方式（施工文档 §9.3 FOREIGN_SOFTEN）。

    外务偏离不改动作本身，只改语气：语气软化会给对方的接受判定加一个
    ``acceptance_penalty``。语气正常时惩罚必须是 0。
    """

    target_country_id: str = Field(min_length=1)
    delivery_tone: DeliveryTone = DeliveryTone.NORMAL
    acceptance_penalty: float = Field(default=0.0, ge=0.0)

    @model_validator(mode="after")
    def _normal_tone_has_no_penalty(self) -> "DiplomaticDelivery":
        """语气正常却带惩罚是自相矛盾的痕迹。

        Returns:
            校验通过的自身实例。

        Raises:
            ValueError: ``delivery_tone`` 为 ``NORMAL`` 但惩罚不为 0。
        """
        if (
            self.delivery_tone is DeliveryTone.NORMAL
            and self.acceptance_penalty != 0.0
        ):
            raise ValueError(
                "delivery_tone=NORMAL must not carry acceptance_penalty="
                f"{self.acceptance_penalty}"
            )
        return self


class DeferredDomesticEffect(_ExecBase):
    """被推迟到后续回合结算的内政代价（施工文档 §9.3 INTERIOR_UNDERMOBILIZE）。

    内政偏离的表现是「这回合少征了人，代价下回合才付」，因此欠账必须显式
    排进世界状态里等待兑现，而不是当场悄悄扣掉。
    """

    effect_id: str = Field(min_length=1)
    country_id: str = Field(min_length=1)
    apply_on_turn: int = Field(ge=1)
    shortfall_manpower: int = Field(default=0, ge=0)
    stability_cost: float = Field(default=0.0, ge=0.0)
    source_seat: CourtSeat
    reason_code: str = Field(min_length=1)


class ExecutionDeviation(_ExecBase):
    """一次偏离判定的完整痕迹（施工文档 §9.3 / §2.4 / §2.8）。

    ``triggered`` 表示判定被掷出且命中，``applied`` 表示确实改写了命令。
    两者分开是因为「掷中了但本回合没有可作用的命令」也必须留痕，此时
    ``applied=False`` 且 ``reason_code`` 用 :data:`NO_APPLICABLE_COMMAND`。

    ``before`` / ``after`` 存改写前后的机器值快照（字符串化，便于直接展示）；
    ``rng_seed`` / ``rng_roll`` 保证同一状态重放可复算（§2.8 禁用内置 ``hash()``）。
    """

    seat: CourtSeat
    kind: DeviationKind
    triggered: bool = False
    applied: bool = False
    reason_code: str = ""
    before: str = ""
    after: str = ""
    rng_seed: str = ""
    rng_roll: float = Field(default=0.0, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _applied_implies_triggered(self) -> "ExecutionDeviation":
        """没触发就不可能被应用；应用了就必须写清原因。

        Returns:
            校验通过的自身实例。

        Raises:
            ValueError: ``applied`` 为真但 ``triggered`` 为假，或 ``applied``
                为真却没有 ``reason_code``。
        """
        if self.applied and not self.triggered:
            raise ValueError(
                f"deviation {self.kind.value} on seat {self.seat.value} is "
                "applied but not triggered"
            )
        if self.applied and not self.reason_code:
            raise ValueError(
                f"deviation {self.kind.value} on seat {self.seat.value} is "
                "applied but carries no reason_code"
            )
        return self


class ExecutionContext(_ExecBase):
    """官方命令与实际执行的分离容器（施工文档 §9.1，对应 §2.2 不变量）。

    ``official_command_id`` 指向朝廷裁定产出的那份**官方**命令；
    ``effective_command`` 是偏离改写后**真正被引擎执行**的命令。二者必须并存，
    这样「朝廷说的」与「实际做的」才能同时呈现给玩家。
    """

    official_command_id: str = Field(min_length=1)
    effective_command: TurnCommandSet
    resource_envelope: ResourceEnvelope
    # 键为目标国家 id。
    diplomatic_delivery: dict[str, DiplomaticDelivery] = Field(default_factory=dict)
    deferred_domestic_effects: tuple[DeferredDomesticEffect, ...] = ()
    deviations: tuple[ExecutionDeviation, ...] = ()
    # B5 合流契约 D-210：只携带本回合已经通过 B 侧解析/校验的四臣奏报。
    # 字段带缺省值，旧 executed_commands.payload_json 无需迁移即可重放。
    validated_memos: dict[CourtSeat, CourtMemo] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validated_memo_keys_match_seats(self) -> "ExecutionContext":
        """奏报表只能含四臣，且键必须与判别联合中的 ``memo.seat`` 一致。"""
        for seat, memo in self.validated_memos.items():
            if seat is CourtSeat.MONARCH:
                raise ValueError("validated_memos must not contain MONARCH")
            if seat is not memo.seat:
                raise ValueError(
                    f"validated_memos key {seat.value!r} does not match "
                    f"memo.seat {memo.seat.value!r}"
                )
        return self

    @model_validator(mode="after")
    def _delivery_keys_match_targets(self) -> "ExecutionContext":
        """送达表的键必须与其载荷里的目标国一致。

        Returns:
            校验通过的自身实例。

        Raises:
            ValueError: 某个键与对应 :class:`DiplomaticDelivery` 的
                ``target_country_id`` 不一致。
        """
        for key, delivery in self.diplomatic_delivery.items():
            if key != delivery.target_country_id:
                raise ValueError(
                    f"diplomatic_delivery key {key!r} does not match "
                    f"target_country_id {delivery.target_country_id!r}"
                )
        return self


__all__ = [
    "NO_APPLICABLE_COMMAND",
    "DeliveryTone",
    "LineStatus",
    "AdvisoryLine",
    "LineBreach",
    "AdvisoryLineReport",
    "ResourceEnvelope",
    "DiplomaticDelivery",
    "DeferredDomesticEffect",
    "ExecutionDeviation",
    "ExecutionContext",
]
