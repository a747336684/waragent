"""修正栈——世界层与朝廷层之间唯一的双向接缝。

依据：冻结契约 §二（§2.1 契约 / §2.2 结算口径 / §2.4 消费方登记表）。

**本文件在 A1 交付后对双方冻结**：任何一方要改动 ``ModifierKind`` /
``Modifier`` / ``resolve()`` 的形状，都必须先走冻结契约 §七.2 的补契约流程。

设施、科技、时代、国策、遗产对世界数值的一切影响都必须经本模块汇流，
不得直接改世界层引擎代码（§2.3）。世界层只认 ``ModifierKind``，永远不问
一条修正项背后是什么。
"""
from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import TYPE_CHECKING, Callable

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:  # pragma: no cover - 仅类型标注；运行时不 import，避开循环依赖
    from app.domain.enums import FacilityKind
    from app.domain.ruleset import Ruleset
    from app.domain.world import WorldState


class ModifierKind(str, Enum):
    """十四个修正项种类（冻结契约 §2.1，逐字不变）。

    新增 kind 属契约变更（§七.2），并须同步更新 §2.4 的消费方登记表。
    """

    FOOD_YIELD = "FOOD_YIELD"
    INDUSTRY_YIELD = "INDUSTRY_YIELD"
    GOLD_YIELD = "GOLD_YIELD"
    TAX_RATE = "TAX_RATE"
    TRADE_ROUTE_VALUE = "TRADE_ROUTE_VALUE"
    POPULATION_GROWTH = "POPULATION_GROWTH"
    POPULATION_CAP = "POPULATION_CAP"
    MOBILIZATION_CEILING = "MOBILIZATION_CEILING"
    CONSTRUCTION_SPEED = "CONSTRUCTION_SPEED"
    RESEARCH_RATE = "RESEARCH_RATE"
    SUPPLY_RANGE = "SUPPLY_RANGE"
    FORTIFICATION = "FORTIFICATION"
    STABILITY_DRIFT = "STABILITY_DRIFT"
    DIPLOMATIC_ACCEPTANCE = "DIPLOMATIC_ACCEPTANCE"


class ModifierSource(str, Enum):
    """六个源。TERRAIN / FACILITY 由世界层产出，其余四个由朝廷层产出。"""

    TERRAIN = "TERRAIN"
    FACILITY = "FACILITY"
    ERA = "ERA"
    TECH = "TECH"
    POLICY = "POLICY"
    LEGACY = "LEGACY"


class ModifierScope(str, Enum):
    WORLD = "WORLD"
    COUNTRY = "COUNTRY"
    REGION = "REGION"
    CELL = "CELL"


# §2.2.2：作用域链的规范次序（由宽到窄）。``resolve()`` 内部按它重排传入的
# scope_chain，**不信任调用方给的顺序**——浮点加乘不满足结合律，两个调用方
# 给出不同顺序时结果会在末位上不同，而两侧测试都要求逐位相等。
SCOPE_ORDER: tuple[ModifierScope, ...] = (
    ModifierScope.WORLD,
    ModifierScope.COUNTRY,
    ModifierScope.REGION,
    ModifierScope.CELL,
)

# §2.4：本步**两个**不接线的 kind。两者都必须保留 clamp 声明，但除此之外
# 任何 modifier 效果配置里出现它们即**报错**（不是告警）。
UNWIRED_KINDS: frozenset[ModifierKind] = frozenset(
    {ModifierKind.STABILITY_DRIFT, ModifierKind.DIPLOMATIC_ACCEPTANCE}
)


class Modifier(BaseModel):
    """一条修正项。``source_id`` 进事件与纪要，回答「为什么是这个数」。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: ModifierKind
    source: ModifierSource
    source_id: str = Field(min_length=1)
    scope: ModifierScope
    scope_id: str = ""  # WORLD 时为空串
    add: float = 0.0
    mul: float = 1.0


class ModifierClampEvent(BaseModel):
    """一次发生过的修正栈夹取；WorldState 每回合只保留当前回合（D-218）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    event_id: str = Field(min_length=64, max_length=64)
    turn: int = Field(ge=0)
    kind: ModifierKind
    scope_path: list[str] = Field(default_factory=list)
    raw_value: float
    clamped_value: float
    source_ids: list[str] = Field(default_factory=list)


class ResolvedValue(BaseModel):
    """一次结算的全部交代。纪要与界面的「为什么是这个数」全由它回答。

    禁止事后反推：``applied`` 就是参与本次结算的全部修正项，按应用次序排列。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: ModifierKind
    base: float
    value: float  # 夹取后的最终值
    clamped: bool = False
    applied: list[Modifier] = Field(default_factory=list)

    def clamp_payload(self) -> dict[str, object]:
        """夹取事件的结构化载荷（§2.2.4：夹取一旦发生就产事件、不静默）。

        发事件的动作留在引擎层：``DomainEvent`` 需要 ``simulation_id`` /
        ``turn`` / ``sequence``，而 ``resolve()`` 拿不到世界，无法构造事件。
        本方法把载荷凑齐，谁调 resolve 谁发事件。[自行决断 D-124]
        """
        # 夹前值由 ``applied`` 现算，**不存成第六个字段**：§2.1 的 ResolvedValue 是
        # 冻结模型（extra="forbid"），只有五个字段，动它就是改契约。下面的三行必须
        # 与 resolve() 的聚合次序**逐位一致**（先累加、再累乘、最后相乘），否则
        # 浮点末位会差——配套测试断言它与 resolve() 内部的 raw 逐位相等。
        total_add = 0.0
        total_mul = 1.0
        for m in self.applied:
            total_add += m.add
        for m in self.applied:
            total_mul *= m.mul
        raw = (self.base + total_add) * total_mul
        return {
            "kind": self.kind.value,
            "base": self.base,
            "raw_value": raw,
            "clamped_value": self.value,
            "source_ids": [f"{m.source.value}:{m.source_id}" for m in self.applied],
        }


# ------------------------------------------------------------------ provider 注册表
ModifierProvider = Callable[["WorldState"], list[Modifier]]

PROVIDERS: dict[ModifierSource, ModifierProvider] = {}


def register_provider(source: ModifierSource, fn: ModifierProvider) -> None:
    """同一个 source 重复注册即报错。

    静默覆盖会让一整类修正项凭空消失，而两侧测试都会是绿的。
    """
    if source in PROVIDERS:
        raise ValueError(
            f"modifier provider for source {source.value!r} is already registered; "
            "silent overwrite would make a whole class of modifiers vanish"
        )
    PROVIDERS[source] = fn


def collect_modifiers(world: "WorldState") -> list[Modifier]:
    """一回合采一次（§4.4 UPKEEP ①），结果存入回合上下文供全相复用。

    ``ruleset_id == ""`` 时返回空列表（§4.3 的 feature flag）。
    绝不在循环里重复采集：一是性能（168 格 × 8 国会把 provider 调爆），
    二是一致性（同一回合内不得出现两份不同的修正集）。
    """
    if not getattr(world, "ruleset_id", ""):
        return []
    out: list[Modifier] = []
    # 按枚举声明次序递一调用，而不是按 dict 插入次序——后者取决于注册时机。
    for source in ModifierSource:
        provider = PROVIDERS.get(source)
        if provider is None:
            continue
        out.extend(provider(world))
    out.sort(key=lambda m: (m.kind.value, m.scope.value, m.scope_id, m.source.value, m.source_id))
    return out


# --------------------------------------------------- 回合内复用（§〇 UPKEEP ①）
# 采集结果按「模拟 -> [(回合, 世界, 修正集)]」缓存。每个 simulation 只保留最近
# 一个回合，新回合顶掉旧回合，因此缓存大小不随回合数增长。
#
# [自行决断 D-137] 为何键里必须带上「哪个世界对象」：同一回合内存在**两个**世界
# ——权威世界，以及 DECISION 阶段给大臣看的 ``world_for_decisions`` 副本。只按
# ``sim_id`` 分键时，B 对副本调 ``country_yield_summary()`` 会命中权威世界的修正栈，
# 再套到副本自己的 ``cell_state`` 上。A2 阶段两个 provider 都返回空列表，零差异；
# 一到 A4 设施上线，大臣就会读到「来自自己看不见的设施」的产出，而两侧测试全绿。
# 分键后，每个世界拿到与自己 ``cell_state`` 一致的修正集，而「一回合只采一次、
# 全相复用」对**每一个**世界仍然成立（§3.2 禁的是在循环里重采，不是禁两个不同世界
# 各有一份）。
#
# 为何存强引用而不是 ``id(world)``：``id()`` 会在对象被回收后被复用，于是一个
# 新世界可能凭空命中旧世界的缓存。持强引用使 ``is`` 比较永远可信；代价是本
# 回合内多持几个世界的引用，而它们在本回合内本来就活着，下一回合即被顶掉。
_TURN_MODIFIERS: dict[str, list[tuple[int, "WorldState", list[Modifier]]]] = {}

# 同一 simulation 同一回合最多缓存几个世界。正常只有两个（权威 + 决策副本）；
# 上限只为抦住「在循环里造世界」的测试把字典撑大。超过上限只会导致重采，
# **不会导致返回错的修正集**——正确性不依赖这个数字。
_TURN_MODIFIERS_MAX_WORLDS = 4


def turn_modifiers(world: "WorldState", turn: int) -> list[Modifier]:
    """本回合的修正集，一回合只真采一次（§〇 UPKEEP ① 的「全相复用」）。

    为什么需要这层缓存：六个世界层钩子的签名被冻结为
    ``(world, turn, seq_start)``，而 ``turn_orchestrator.py`` 在 A1 之后对双方冻结。
    钩子拿不到编排器的局部变量，能穿过去的通道只有 ``world`` 与模块级状态。
    没有它，A2 就只能在每个钩子里重新 ``collect_modifiers()``——那正是
    ``collect_modifiers`` 的文档明令禁止的事（同一回合内出现两份不同的修正集）。

    未命中时现采并缓存，而不是报错、也不是返回空列表：返回空列表会让直接
    单测钩子的人静默拿到「没有任何修正」的假象，而报错会让钩子无法脱离
    编排器单独测试。
    """
    prepare_modifier_clamp_events(world, turn)
    sim_id = getattr(getattr(world, "simulation", None), "id", "")
    entries = _TURN_MODIFIERS.get(sim_id)
    if entries:
        # 新回合一到，旧回合的全部世界一起丢掉（包括那些强引用）。
        entries = [e for e in entries if e[0] == turn]
        for entry_turn, entry_world, mods in entries:
            if entry_turn == turn and entry_world is world:
                _TURN_MODIFIERS[sim_id] = entries
                return mods
    else:
        entries = []
    mods = collect_modifiers(world)
    entries.append((turn, world, mods))
    _TURN_MODIFIERS[sim_id] = entries[-_TURN_MODIFIERS_MAX_WORLDS:]
    return mods


# ------------------------------------------------------------------ 设施解锁门（§5.3）
FacilityGate = Callable[["WorldState", str, "FacilityKind"], bool]

_FACILITY_GATES: list[FacilityGate] = []


def register_facility_gate(fn: FacilityGate) -> None:
    """中立注册表。B 在 B2 注册科技门；A 只问「解锁了吗」。"""
    _FACILITY_GATES.append(fn)


def is_facility_unlocked(
    world: "WorldState", country_id: str, facility: "FacilityKind"
) -> bool:
    """未注册时返回 ``True``——没有科技层就没有限制。

    A4 与 B2 可并行、无先后保证；这是正确行为，不是降级。
    A 拿到 ``False`` 只记 ``GATE_LOCKED``，**不记也不猜原因**。
    """
    for gate in _FACILITY_GATES:
        if not gate(world, country_id, facility):
            return False
    return True


def reset_registries() -> None:
    """清空 PROVIDERS、可见性登记与解锁门。**只给测试夹具用**（§2.5）。

    签名与 ``bootstrap_registries()`` 同属 A1 冻结——一个没被冻结的函数
    不能被写进强制测试纪律。
    """
    PROVIDERS.clear()
    _FACILITY_GATES.clear()
    _TURN_MODIFIERS.clear()
    # 延迟 import：visibility 不依赖本模块，本模块也不应在导入期依赖它。
    from app.domain.visibility import _reset_visibility

    _reset_visibility()


# ------------------------------------------------------------------ 结算
def _mod_sort_key(m: Modifier) -> tuple[str, str]:
    """§2.2.3：同 kind 同 scope 的多条按 ``(source, source_id)`` 字典序稳定排序。"""
    return (m.source.value, m.source_id)


def resolve(
    base: float,
    kind: ModifierKind,
    scope_chain: list[tuple[ModifierScope, str]],
    mods: list[Modifier],
    ruleset: "Ruleset | None" = None,
) -> ResolvedValue:
    """聚合一个 kind 在给定作用域链上的全部修正项。

    口径（§2.2，冻结）：
      1. 公式恒为 ``value = (base + Σadd) × Πmul``，**先加后乘**，无例外。
      2. 四层的 add 与 mul 全部参与同一次聚合，**不分层结算**。
      3. 内部按 ``SCOPE_ORDER`` 重排 ``scope_chain``，不信任调用方给的顺序。
      4. 聚合结果按规则包的 clamp 夹取；发生夹取则 ``clamped=True``。
    """
    # 链上同一 scope 只取首次出现的 scope_id，并按规范次序重排。
    chain: dict[ModifierScope, str] = {}
    for scope, scope_id in scope_chain:
        if scope not in chain:
            chain[scope] = "" if scope is ModifierScope.WORLD else scope_id

    applied: list[Modifier] = []
    for scope in SCOPE_ORDER:
        if scope not in chain:
            continue
        wanted_id = chain[scope]
        bucket = [
            m
            for m in mods
            if m.kind is kind and m.scope is scope and m.scope_id == wanted_id
        ]
        bucket.sort(key=_mod_sort_key)
        applied.extend(bucket)

    total_add = 0.0
    total_mul = 1.0
    for m in applied:
        total_add += m.add
    for m in applied:
        total_mul *= m.mul

    raw = (base + total_add) * total_mul
    value = raw
    clamped = False
    clamp_for = getattr(ruleset, "clamp_for", None) if ruleset is not None else None
    if clamp_for is not None:
        bounds = clamp_for(kind)
        if bounds is not None:
            lo, hi = bounds
            if lo is not None and value < lo:
                value = lo
                clamped = True
            if hi is not None and value > hi:
                value = hi
                clamped = True

    return ResolvedValue(
        kind=kind,
        base=base,
        value=value,
        clamped=clamped,
        applied=applied,
    )


def _normalized_scope_path(
    scope_chain: list[tuple[ModifierScope, str]],
) -> list[str]:
    """与 ``resolve`` 相同的“首次出现 + 宽到窄”规则生成稳定作用域路径。"""
    chain: dict[ModifierScope, str] = {}
    for scope, scope_id in scope_chain:
        if scope not in chain:
            chain[scope] = "" if scope is ModifierScope.WORLD else str(scope_id)
    return [
        scope.value if scope is ModifierScope.WORLD else f"{scope.value}:{chain[scope]}"
        for scope in SCOPE_ORDER
        if scope in chain
    ]


def prepare_modifier_clamp_events(world: "WorldState", turn: int) -> None:
    """丢弃非当前回合的夹取记录；兼容局永远保持空容器。"""
    current = list(getattr(world, "modifier_clamp_events", None) or [])
    if not getattr(world, "ruleset_id", "") or any(
        int(event.turn) != int(turn) for event in current
    ):
        world.modifier_clamp_events = []


def resolve_for_world(
    world: "WorldState",
    turn: int,
    base: float,
    kind: ModifierKind,
    scope_chain: list[tuple[ModifierScope, str]],
    mods: list[Modifier],
    ruleset: "Ruleset | None" = None,
) -> ResolvedValue:
    """保持 ``resolve`` 冻结算术，并在发生 clamp 时写入确定、去重的当前回合事件。"""
    prepare_modifier_clamp_events(world, turn)
    result = resolve(base, kind, scope_chain, mods, ruleset)
    if not result.clamped or not getattr(world, "ruleset_id", ""):
        return result

    payload = result.clamp_payload()
    scope_path = _normalized_scope_path(scope_chain)
    identity = {
        "turn": int(turn),
        "kind": kind.value,
        "scope_path": scope_path,
        "raw_value": payload["raw_value"],
        "clamped_value": payload["clamped_value"],
        "source_ids": payload["source_ids"],
    }
    canonical = json.dumps(identity, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    event = ModifierClampEvent(
        event_id=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        turn=int(turn),
        kind=kind,
        scope_path=scope_path,
        raw_value=float(payload["raw_value"]),
        clamped_value=float(payload["clamped_value"]),
        source_ids=list(payload["source_ids"]),
    )
    events = list(getattr(world, "modifier_clamp_events", None) or [])
    if not any(existing.event_id == event.event_id for existing in events):
        events.append(event)
        events.sort(key=lambda item: item.event_id)
        world.modifier_clamp_events = events
    return result


__all__ = [
    "PROVIDERS",
    "SCOPE_ORDER",
    "UNWIRED_KINDS",
    "FacilityGate",
    "Modifier",
    "ModifierClampEvent",
    "ModifierKind",
    "ModifierProvider",
    "ModifierScope",
    "ModifierSource",
    "ResolvedValue",
    "collect_modifiers",
    "is_facility_unlocked",
    "register_facility_gate",
    "prepare_modifier_clamp_events",
    "register_provider",
    "reset_registries",
    "resolve",
    "resolve_for_world",
    "turn_modifiers",
]
