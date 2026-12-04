"""v2.0 五席朝廷：额度线的纯计算服务（施工文档 §8.2 / §8.3）。

墙与线的分界（§2.4 / §8.1）：本模块**只记账，不拦截**。它既不修改世界，也不
阻止任何命令——越线只产生 :class:`LineBreach` 痕迹；旧 ``action_validator``
继续独占「墙」的职责，16 个 ``ValidationCode`` 一个不增（§2.2 不变量）。

两份口径（§8.2 要求同时保存）：

* ``projected``：君主裁断当时按命令**预估**的占用，由 :class:`CommandCostEstimator`
  从命令与回合初世界推算。
* ``actual``：回合结算之后的**真实**占用，由 :func:`measure_actual_cost` 从执行
  前后的资源快照相减得到。

两份都要留，因为「预估没越线但实际越了」本身就是要展示给玩家的信息。

``unknown`` 语义（§8.2 末句）：大臣没给线就是没给线，一律记 ``UNKNOWN``，
**禁止用 0 代替不知道**——0 是「一分钱都不许花」，与「没说」是两回事。

模块边界（§2.7）：只读 ``world`` 的账面数字与 ``military_constants``，不调用
其他引擎模块的内部实现，也不写回世界。
"""
from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field

from app.domain.commands import TurnCommandSet
from app.domain.court_memos import AdvisoryLimits, LimitSource
from app.domain.enums import MilitaryAction
from app.domain.execution import (
    AdvisoryLine,
    AdvisoryLineReport,
    LineBreach,
    LineStatus,
)
from app.domain.world import WorldState

# 与 mobilization.py 的工事上限保持一致：已满级的地区不再产生花费。
# [自行决断 D-59] 这不是新平衡数值（§2.9 针对的是影响结算的新数值），而是对
# 既有引擎字面量的镜像；引擎改了这里必须同改，测试用例锁死两者一致。
FORTIFICATION_LEVEL_MAX: int = 4

# REINFORCE_FRONT 的 commitment 硬区间，与 mobilization.py 的 clamp 一致。
REINFORCE_COMMITMENT_MIN: float = 0.10
REINFORCE_COMMITMENT_MAX: float = 1.00

# actual 口径没有动作归属（它是回合结算后的净差额），用一个固定 id 占位。
ACTUAL_ACTION_ID: str = "actual:aggregate"

# 浮点比较容差：小于它的越线量视为噪声，判 WITHIN。
_EPSILON: float = 1e-6


class _LimitBase(BaseModel):
    """本模块模型基类：拒绝未知字段，赋值时同样校验。"""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def action_id_for(country_id: str, turn: int, index: int, action: MilitaryAction) -> str:
    """为一条军事命令生成确定性动作 id（施工文档 §8.2「涉及动作 ID」）。

    命令本身没有 id，而 :class:`LineBreach` 要求把越线对应到具体动作，因此
    这里用「国家 + 回合 + 槽位序号 + 动作名」拼一个稳定串。**不用随机 UUID**：
    §16.3 要求同种子重放逐字节一致（§2.8 确定性）。

    输入：国家 id、回合号、军事槽位序号（从 0 起）、动作枚举。
    输出：形如 ``asteria:t3:mil0:MOBILIZE`` 的确定性字符串。
    异常：无。
    """
    return f"{country_id}:t{turn}:mil{index}:{action.value}"


class CostLineItem(_LimitBase):
    """单条军事命令折算出的资源占用（施工文档 §8.2）。

    ``estimated=True`` 表示该项受运输上限、真实国库等执行期因素影响，只是
    **意图上界**而非精确值。projected 口径本就是意图，因此这不是缺陷；把它
    显式标出来是为了让纪要能区分「算得准的」与「算的是打算花多少」。
    """

    action_id: str = Field(min_length=1)
    action: str = Field(min_length=1)
    gold: float = Field(default=0.0, ge=0.0)
    manpower: int = Field(default=0, ge=0)
    food: float = Field(default=0.0, ge=0.0)
    stability_cost: float = Field(default=0.0, ge=0.0)
    estimated: bool = False


class EstimatedCommandCost(_LimitBase):
    """一份命令（或一回合实际结算）折算出的资源占用总账（施工文档 §8.2）。

    这是 :meth:`CommandCostEstimator.estimate` 的返回类型。聚合值一律由
    ``items`` 求和得出，不另存一份可能与明细对不上的冗余总数。
    """

    country_id: str = Field(min_length=1)
    turn: int = Field(ge=1)
    items: tuple[CostLineItem, ...] = ()

    @property
    def gold(self) -> float:
        """本回合命令占用的金钱总额。"""
        return round(sum(item.gold for item in self.items), 6)

    @property
    def manpower(self) -> int:
        """本回合命令占用的人力总数。"""
        return sum(item.manpower for item in self.items)

    @property
    def food(self) -> float:
        """本回合命令占用的粮食总额。"""
        return round(sum(item.food for item in self.items), 6)

    @property
    def stability_cost(self) -> float:
        """本回合命令造成的稳定度代价总额。"""
        return round(sum(item.stability_cost for item in self.items), 6)

    def value_for(self, line: AdvisoryLine) -> float:
        """取某条额度线对应的机器占用值。

        输入：:class:`AdvisoryLine` 枚举成员。
        输出：该线对应的占用量（人力线返回浮点化的整数）。
        异常：ValueError —— 传入了本函数未覆盖的线。
        """
        if line is AdvisoryLine.FINANCE_GOLD:
            return self.gold
        if line in (AdvisoryLine.FINANCE_MANPOWER, AdvisoryLine.INTERIOR_MANPOWER):
            return float(self.manpower)
        if line is AdvisoryLine.FINANCE_FOOD:
            return self.food
        if line is AdvisoryLine.INTERIOR_STABILITY:
            return self.stability_cost
        raise ValueError(f"unhandled advisory line {line!r}")

    def action_ids_for(self, line: AdvisoryLine) -> tuple[str, ...]:
        """取造成该线占用的动作 id 列表（施工文档 §8.2「涉及动作 ID」）。

        输入：:class:`AdvisoryLine` 枚举成员。
        输出：占用量大于 0 的动作 id 元组，保持命令中的槽位顺序。
        异常：ValueError —— 传入了本函数未覆盖的线。
        """
        if line is AdvisoryLine.FINANCE_GOLD:
            picked = [i for i in self.items if i.gold > 0.0]
        elif line in (AdvisoryLine.FINANCE_MANPOWER, AdvisoryLine.INTERIOR_MANPOWER):
            picked = [i for i in self.items if i.manpower > 0]
        elif line is AdvisoryLine.FINANCE_FOOD:
            picked = [i for i in self.items if i.food > 0.0]
        elif line is AdvisoryLine.INTERIOR_STABILITY:
            picked = [i for i in self.items if i.stability_cost > 0.0]
        else:
            raise ValueError(f"unhandled advisory line {line!r}")
        return tuple(item.action_id for item in picked)


class ResourceSnapshot(_LimitBase):
    """一个国家在某一时刻的资源账面（用于 actual 口径求差）。"""

    gold: float = Field(ge=0.0)
    manpower_available: int = Field(ge=0)
    food: float = Field(ge=0.0)
    stability: float = Field(ge=0.0, le=1.0)


def snapshot_resources(world: WorldState, country_id: str) -> ResourceSnapshot:
    """读取一个国家当前的资源账面。

    输入：世界状态、国家 id。
    输出：:class:`ResourceSnapshot`。
    异常：ValueError —— 世界里没有这个国家。
    """
    country = world.countries.get(country_id)
    if country is None:
        raise ValueError(f"country {country_id!r} is not in the world")
    return ResourceSnapshot(
        gold=float(country.treasury),
        manpower_available=int(country.manpower_available),
        food=float(country.food_stock),
        stability=float(country.stability),
    )


def measure_actual_cost(
    *,
    country_id: str,
    turn: int,
    before: ResourceSnapshot,
    after: ResourceSnapshot,
) -> EstimatedCommandCost:
    """由执行前后的资源快照求出 actual 口径的真实占用（施工文档 §8.2）。

    只取**减少**的部分：回合内的收入、战利品等增量不是「占用」，记 0 而不是负数。
    actual 没有动作归属（它是净差额），因此聚合成一条 :data:`ACTUAL_ACTION_ID` 明细。

    输入：国家 id、回合号、执行前快照、执行后快照。
    输出：:class:`EstimatedCommandCost`。
    异常：ValidationError —— 回合号小于 1 或国家 id 为空。
    """
    item = CostLineItem(
        action_id=ACTUAL_ACTION_ID,
        action=ACTUAL_ACTION_ID,
        gold=max(0.0, round(before.gold - after.gold, 6)),
        manpower=max(0, before.manpower_available - after.manpower_available),
        food=max(0.0, round(before.food - after.food, 6)),
        stability_cost=max(0.0, round(before.stability - after.stability, 6)),
    )
    return EstimatedCommandCost(country_id=country_id, turn=turn, items=(item,))


class CommandCostEstimator:
    """把一份官方命令折算成机器可比的资源占用（施工文档 §8.2）。

    纯计算：不修改世界、不发事件、不拦截任何命令。非法目标一律**跳过不记账**
    ——那是旧 ``action_validator`` 的地盘（§8.1），线不该替墙表态。
    """

    def estimate(
        self, command: TurnCommandSet, world: WorldState
    ) -> EstimatedCommandCost:
        """按命令与回合初世界推算资源占用（施工文档 §8.2 指定签名）。

        折算口径逐条对齐 ``engine/mobilization.py`` 的真实公式：

        * ``MOBILIZE``：``ceil(manpower_available * clamp(commitment))`` 名新兵，
          花费 ``round(batch * mobilize_cost_per_troop)``，稳定代价一个固定档。
        * ``FORTIFY``：``fortify_cost_base * (fortification_level + 1)``；
          目标不存在、不归本国或已满级则不记账。
        * ``REINFORCE_FRONT``：按意图转运量估算，标 ``estimated=True``——真实
          转运量还要受运输上限与国库夹逼，那属执行期，projected 口径不预判。

        其余动作（``HOLD`` / ``ASSAULT`` / ``RECON`` 等）在命令层不直接花钱，
        不产生明细；它们的实际消耗由 actual 口径覆盖。

        输入：一份官方命令、回合初（UPKEEP 之后）的世界状态。
        输出：:class:`EstimatedCommandCost`。
        异常：ValueError —— 命令或世界为 ``None``，或命令的国家不在世界里。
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

        mc = world.military_constants
        items: list[CostLineItem] = []
        for index, mil in enumerate(command.military):
            action = mil.action
            action_id = action_id_for(command.country_id, command.turn, index, action)

            if action is MilitaryAction.MOBILIZE:
                raw = (
                    mil.commitment
                    if mil.commitment is not None
                    else mc.mobilize_ratio_default
                )
                ratio = max(
                    mc.mobilize_ratio_min, min(mc.mobilize_ratio_max, float(raw))
                )
                batch = int(math.ceil(country.manpower_available * ratio))
                if batch <= 0:
                    continue
                items.append(
                    CostLineItem(
                        action_id=action_id,
                        action=action.value,
                        gold=float(round(batch * mc.mobilize_cost_per_troop)),
                        manpower=batch,
                        stability_cost=float(mc.mobilize_stability_cost),
                    )
                )
                continue

            if action is MilitaryAction.FORTIFY:
                region = world.regions.get(mil.target_id) if mil.target_id else None
                if region is None:
                    continue
                if region.controller_country_id != command.country_id:
                    continue
                if region.fortification_level >= FORTIFICATION_LEVEL_MAX:
                    continue
                gold = float(mc.fortify_cost_base * (region.fortification_level + 1))
                if gold <= 0.0:
                    continue
                items.append(
                    CostLineItem(
                        action_id=action_id, action=action.value, gold=gold
                    )
                )
                continue

            if action is MilitaryAction.REINFORCE_FRONT:
                raw = mil.commitment if mil.commitment is not None else 1.0
                ratio = max(
                    REINFORCE_COMMITMENT_MIN,
                    min(REINFORCE_COMMITMENT_MAX, float(raw)),
                )
                transfer = int(math.ceil(country.manpower_mobilized * ratio))
                gold = float(round(transfer * mc.move_cost_per_troop))
                if transfer <= 0 and gold <= 0.0:
                    continue
                items.append(
                    CostLineItem(
                        action_id=action_id,
                        action=action.value,
                        gold=gold,
                        estimated=True,
                    )
                )
                continue

        return EstimatedCommandCost(
            country_id=command.country_id,
            turn=command.turn,
            items=tuple(items),
        )


def _threshold_for(
    line: AdvisoryLine, limits: AdvisoryLimits
) -> tuple[float | None, LimitSource]:
    """取某条线的阈值与来源；任一为未知则整条线判未知。

    [自行决断 D-60] 数值与来源只要有一个说不清，就整条线记 ``UNKNOWN``，
    不做「有值但来源不明」的半信半疑态。:class:`LineBreach` 的校验器本就禁止
    这种组合，在这里收口比让模型层抛异常更早、更好排查。

    输入：额度线枚举、两条线的归一结果。
    输出：``(阈值或 None, 来源)``；未知时固定返回 ``(None, LimitSource.UNKNOWN)``。
    异常：ValueError —— 传入了本函数未覆盖的线。
    """
    if line is AdvisoryLine.FINANCE_GOLD:
        value, source = limits.finance_gold, limits.finance_source
    elif line is AdvisoryLine.FINANCE_MANPOWER:
        value, source = limits.finance_manpower, limits.finance_source
    elif line is AdvisoryLine.FINANCE_FOOD:
        value, source = limits.finance_food, limits.finance_source
    elif line is AdvisoryLine.INTERIOR_MANPOWER:
        value, source = limits.interior_manpower, limits.interior_source
    elif line is AdvisoryLine.INTERIOR_STABILITY:
        value, source = limits.stability_cost, limits.stability_cost_source
    else:
        raise ValueError(f"unhandled advisory line {line!r}")

    if value is None or source is LimitSource.UNKNOWN:
        return None, LimitSource.UNKNOWN
    return float(value), source


class LimitComparisonService:
    """把机器算出的占用与大臣划下的线逐条比对（施工文档 §8.2）。

    比对结果只是痕迹：越线**不会**把命令改成 ``HOLD``，也不会回写世界。旧引擎
    仍按真实资源做部分执行与自然后果（§8.2 末段）。
    """

    def compare(
        self, cost: EstimatedCommandCost, limits: AdvisoryLimits
    ) -> AdvisoryLineReport:
        """生成 projected（预计越线）报告（施工文档 §8.2 指定签名）。

        输入：预估占用、两条咨询线。
        输出：只填了 ``projected`` 的 :class:`AdvisoryLineReport`。
        异常：ValueError —— 入参为 ``None``。
        """
        if cost is None:
            raise ValueError("cost must not be None")
        if limits is None:
            raise ValueError("limits must not be None")
        return AdvisoryLineReport(
            country_id=cost.country_id,
            turn=cost.turn,
            projected=self._breaches(cost, limits),
        )

    def compare_actual(
        self,
        report: AdvisoryLineReport,
        cost: EstimatedCommandCost,
        limits: AdvisoryLimits,
    ) -> AdvisoryLineReport:
        """把实际占用填进已有报告的 ``actual`` 段，``projected`` 原样保留。

        §8.2 要求一份报告同时持有预计与实际两套越线，但两者产生的时机相差
        整个执行阶段，因此分两次写入，第二次返回**新对象**而不是就地改写。

        输入：已有报告、实际占用、两条咨询线。
        输出：``projected`` 不变、``actual`` 已填的新报告。
        异常：ValueError —— 入参为 ``None``，或报告与实际占用的国家/回合不一致。
        """
        if report is None:
            raise ValueError("report must not be None")
        if cost is None:
            raise ValueError("cost must not be None")
        if limits is None:
            raise ValueError("limits must not be None")
        if report.country_id != cost.country_id or report.turn != cost.turn:
            raise ValueError(
                f"report {report.country_id}:{report.turn} does not match actual "
                f"cost {cost.country_id}:{cost.turn}"
            )
        return report.model_copy(update={"actual": self._breaches(cost, limits)})

    def _breaches(
        self, cost: EstimatedCommandCost, limits: AdvisoryLimits
    ) -> tuple[LineBreach, ...]:
        """逐线比对，按 :class:`AdvisoryLine` 的声明顺序稳定输出五条痕迹。"""
        breaches: list[LineBreach] = []
        for line in AdvisoryLine:
            machine_value = cost.value_for(line)
            threshold, source = _threshold_for(line, limits)

            if threshold is None:
                breaches.append(
                    LineBreach(
                        line=line,
                        status=LineStatus.UNKNOWN,
                        machine_value=machine_value,
                    )
                )
                continue

            delta = round(machine_value - threshold, 6)
            if delta <= _EPSILON:
                breaches.append(
                    LineBreach(
                        line=line,
                        status=LineStatus.WITHIN,
                        machine_value=machine_value,
                        threshold=threshold,
                        threshold_source=source,
                    )
                )
                continue

            breaches.append(
                LineBreach(
                    line=line,
                    status=LineStatus.OVER,
                    machine_value=machine_value,
                    threshold=threshold,
                    threshold_source=source,
                    delta=delta,
                    action_ids=cost.action_ids_for(line),
                )
            )
        return tuple(breaches)


__all__ = [
    "ACTUAL_ACTION_ID",
    "FORTIFICATION_LEVEL_MAX",
    "REINFORCE_COMMITMENT_MAX",
    "REINFORCE_COMMITMENT_MIN",
    "CommandCostEstimator",
    "CostLineItem",
    "EstimatedCommandCost",
    "LimitComparisonService",
    "ResourceSnapshot",
    "action_id_for",
    "measure_actual_cost",
    "snapshot_resources",
]
