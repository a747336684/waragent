"""世界层的两个 provider：TERRAIN 与 FACILITY（冻结契约 §2.1 / §2.4）。**A 独占**。

修正栈是世界层与朝廷层的**唯一**接缝（§二）。本文件只管两个源：
地形给底子，设施给增量。其余四个源（ERA / TECH / POLICY / LEGACY）在
B 的 ``modifier_providers_court.py`` 里，两边永不互相引用。

**为何 provider 只产 Modifier、不直接改任何数值**：一旦允许直接改，「为何是这个数」
就再也答不上来了——``ResolvedValue.applied`` 的溯源能力全靠这条纪律。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from app.domain.modifiers import (
    Modifier,
    ModifierKind,
    ModifierProvider,
    ModifierScope,
    ModifierSource,
)
from app.domain.ruleset import Ruleset, load_ruleset_by_id

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.enums import FacilityKind
    from app.domain.modifiers import FacilityGate
    from app.domain.world import WorldState

# 地形三项产出 → 对应 kind。``STRATEGIC`` 不在列：它不是地形派生量（见
# ``TerrainYieldSpec.get()`` 的说明），而是写在格上的地理常量。
_YIELD_KINDS: tuple[tuple[str, ModifierKind], ...] = (
    ("food", ModifierKind.FOOD_YIELD),
    ("industry", ModifierKind.INDUSTRY_YIELD),
    ("gold", ModifierKind.GOLD_YIELD),
)


def _ruleset_of(world: "WorldState") -> Ruleset | None:
    """取本局规则包。``ruleset_id == ""`` 时返回 ``None``（§4.3 的 feature flag）。

    每次现读而不缓存：``collect_modifiers()`` 一回合只采一次，两个 provider 合计
    两次 YAML 读取，代价可忽；而模块级缓存会制造一个距离 ``reset_registries()``
    很远的隐形状态源，测试间互相污染的账很难查。

    ``RulesetError`` 直接上抛：声明了规则包却加载不了，静默回退到「无修正」会让
    整局以全零产出跑完，而测试全绿。
    """
    ruleset_id = getattr(world, "ruleset_id", "") or ""
    if not ruleset_id:
        return None
    return load_ruleset_by_id(ruleset_id)


def terrain_provider(world: "WorldState") -> list[Modifier]:
    """地形产出——每格三条（缺值的不产），作用域 CELL。

    地形产出以 ``add`` 入栈而不是当成 ``base``：§2.2 的公式是
    ``(base + Σadd) × Πmul``，把地形归入 add 后，设施的百分比加成自然作用在
    「地形 + 设施」的和上，而不是只作用在设施自己头上。

    A1 交付时 ``classical`` 的 ``terrain_profile`` 全为 ``~``，因此本函数当前返回空
    列表——**管道是通的，只是水还没放**。A2 接消费端，A6 填数值。
    """
    ruleset = _ruleset_of(world)
    if ruleset is None:
        return []
    out: list[Modifier] = []
    for cell_key, cell in sorted(world.hex_grid.items()):
        profile = ruleset.terrain_profile.get(cell.terrain)
        if profile is None:
            continue
        for attr, kind in _YIELD_KINDS:
            value = getattr(profile, attr)
            if value is None:
                continue
            out.append(
                Modifier(
                    kind=kind,
                    source=ModifierSource.TERRAIN,
                    source_id=cell.terrain.value,
                    scope=ModifierScope.CELL,
                    scope_id=cell_key,
                    add=float(value),
                    mul=1.0,
                )
            )
    return out


def facility_provider(world: "WorldState") -> list[Modifier]:
    """已建成设施的效果，作用域 CELL。效果表取自规则包的 ``facilities[*].modifiers``。

    只读 ``cell_state`` 里已经**建成**的设施（``facilities``）；在建的在
    ``works_queue`` 里，它不产生任何修正——未完工的粮仓不存粮。
    """
    ruleset = _ruleset_of(world)
    if ruleset is None:
        return []
    out: list[Modifier] = []
    states = getattr(world, "cell_state", None) or {}
    for cell_key, state in sorted(states.items()):
        for facility in sorted(state.facilities, key=lambda f: f.value):
            spec = ruleset.facilities.get(facility)
            if spec is None:
                continue
            for kind, effect in sorted(spec.modifiers.items(), key=lambda kv: kv[0].value):
                out.append(
                    Modifier(
                        kind=kind,
                        source=ModifierSource.FACILITY,
                        source_id=facility.value,
                        scope=ModifierScope.CELL,
                        scope_id=cell_key,
                        add=float(effect.get("add", 0.0)),
                        mul=float(effect.get("mul", 1.0)),
                    )
                )
    return out


def world_facility_gate(
    world: "WorldState", country_id: str, facility: "FacilityKind"
) -> bool:
    """世界层的解锁门：永远放行。

    世界层对「能不能建」本身没有意见——地形与设施位的限制已经在 ``plan_works``
    里判了（NOT_OWNED / SLOTS_FULL），不属于解锁门的职责。真正会拦人的科技门由 B 在
    B2 自行注册。那为何还要注册一道永远放行的门？因为 ``is_facility_unlocked()`` 在
    登记表为空时返回 ``True``，那条路径如果永远跑不到就永远没被测过；注册一道中立门
    能让「多道门与运算」的真实路径在 A1 就被走通一次。
    """
    del world, country_id, facility
    return True


# ``registry_bootstrap`` 从这两张表里取东西注册。导出表而不是导出一个
# ``register_*()`` 函数，是为了把**幂等判断集中在 bootstrap 一处**：
# ``register_provider()`` 重复注册即抛错，而 bootstrap 必须可以连调三次。
WORLD_PROVIDERS: dict[ModifierSource, ModifierProvider] = {
    ModifierSource.TERRAIN: terrain_provider,
    ModifierSource.FACILITY: facility_provider,
}

WORLD_FACILITY_GATES: tuple["FacilityGate", ...] = (world_facility_gate,)


__all__ = [
    "WORLD_FACILITY_GATES",
    "WORLD_PROVIDERS",
    "facility_provider",
    "terrain_provider",
    "world_facility_gate",
]
