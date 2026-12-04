"""朝廷层的四个 provider：ERA / TECH / POLICY / LEGACY。**B 方独占文件**。

A1 只建空桩（四个函数均返回空列表），之后 A 一行不再动（冻结契约 §2.3 / §12）。
B2 填 ERA 与 TECH 两个；POLICY / LEGACY 留给 B3，继续空转。

**B 不需要改 ``registry_bootstrap.py``**（那是 A 的文件且交付后冻结）：它已经在从
本文件的 ``COURT_PROVIDERS`` 表里取函数注册。只要键不变，填实现就自动生效。

一条纪律（§2.1）：provider **只产 ``Modifier``，不直接改任何数值**。时代、科技、
国策、遗产对世界的影响全部经修正栈进，否则「为何是这个数」无法回答。

设施解锁门（§6.3）也住在本文件：``registry_bootstrap`` 只从世界层的
``WORLD_FACILITY_GATES`` 取门，没有朝廷层那一半的取法，而那个文件已对双方冻结。
因此本模块提供幂等的 ``ensure_court_facility_gate()``，由 B 自己的 UPKEEP ⑥ 钩子
每回合调一次（[自行决断 D-172]）；模块导入时**不**自行登记，以免登记顺序
取决于 import 顺序。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Iterable

from app.domain.modifiers import (
    Modifier,
    ModifierProvider,
    ModifierScope,
    ModifierSource,
)
from app.domain.legacy_policy import (
    PolicyModifierSpec,
    legacy_modifier_specs,
    policy_modifier_specs,
    policy_rules,
)
from app.domain.tech import (
    CATCHUP_SOURCE_ID,
    ModifierSpec,
    catchup_modifier_spec,
    eras_behind,
    facility_unlocked,
    tech_rules,
)

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.enums import FacilityKind
    from app.domain.world import WorldState


def _tech_states(world: "WorldState") -> list[tuple[str, object]]:
    """按国家 ID 字典序给出科技状态，保证同一状态重放逐字节一致。"""
    container = getattr(world, "country_tech", None) or {}
    return sorted(container.items(), key=lambda kv: kv[0])


def _emit(
    specs: Iterable[ModifierSpec],
    *,
    source: ModifierSource,
    source_id: str,
    country_id: str,
    seen_world: set[tuple],
) -> list[Modifier]:
    """把规则包里的修正声明绑到具体国家上。

    WORLD 作用域的声明每局只能出一条：它没有 ``scope_id``，按国家循环时
    会重复产出同一条修正，而 ``resolve()`` 是相乘累乘的——重复就是静默加倍。
    """
    out: list[Modifier] = []
    for spec in specs:
        if spec.scope is ModifierScope.WORLD:
            key = (source.value, source_id, spec.kind.value, spec.add, spec.mul)
            if key in seen_world:
                continue
            seen_world.add(key)
            scope_id = ""
        else:
            scope_id = country_id
        out.append(Modifier(
            kind=spec.kind,
            source=source,
            source_id=source_id,
            scope=spec.scope,
            scope_id=scope_id,
            add=spec.add,
            mul=spec.mul,
        ))
    return out


def era_provider(world: "WorldState") -> list[Modifier]:
    """时代带来的修正（作用域 WORLD 或 COUNTRY）。

    **只产当前时代的修正**：旧时代的修正自然不再出现，新时代的下一回合
    重新采集时自然生效——这就是 §6.3 要的「旧的关掉、新的开开」，不需要
    在任何地方手工摸除一条修正。
    """
    rules = tech_rules(world)
    if rules is None:
        return []
    seen_world: set[tuple] = set()
    out: list[Modifier] = []
    for country_id, state in _tech_states(world):
        era = rules.era(getattr(state, "era", "") or "")
        if era is None:
            continue
        out.extend(_emit(
            era.modifiers,
            source=ModifierSource.ERA,
            source_id=era.id,
            country_id=country_id,
            seen_world=seen_world,
        ))
    return out


def tech_provider(world: "WorldState") -> list[Modifier]:
    """已解锁科技的修正，加上落后追赶的那一条 ``RESEARCH_RATE``。

    追赶幅度的自变量是「本国时代序号 与 全世界最高时代序号之差」，**只读那一个
    标量**（§6.4）：不知道是谁领先、也不知道领先了什么，因此它不是情报，
    不进任何事实包。
    """
    rules = tech_rules(world)
    if rules is None:
        return []
    seen_world: set[tuple] = set()
    out: list[Modifier] = []
    for country_id, state in _tech_states(world):
        for tech_id in sorted(set(getattr(state, "unlocked", ()) or ())):
            spec = rules.tech(tech_id)
            if spec is None:
                continue
            out.extend(_emit(
                spec.modifiers,
                source=ModifierSource.TECH,
                source_id=spec.id,
                country_id=country_id,
                seen_world=seen_world,
            ))
        catchup, _warns = catchup_modifier_spec(
            rules, eras_behind(rules, state, world)
        )
        if catchup is not None:
            out.extend(_emit(
                (catchup,),
                source=ModifierSource.TECH,
                source_id=CATCHUP_SOURCE_ID,
                country_id=country_id,
                seen_world=seen_world,
            ))
    return out


def _policy_states(world: "WorldState") -> list[tuple[str, object]]:
    """按国家 ID 字典序给出国策状态，保证同一状态重放逐字节一致。"""
    container = getattr(world, "country_policy", None) or {}
    return sorted(container.items(), key=lambda kv: kv[0])


def _as_emit_spec(spec: PolicyModifierSpec) -> ModifierSpec:
    """把国策侧的规格折成 ``_emit`` 认的那种。

    国策与遗产的规格允许 ``add`` / ``mul`` 为 ``None``（未定价），而
    ``Modifier`` 要的是实数，所以这里把「未填」折成中性值（加零、乘一）。
    调用方已先滤掉了**整条**未定价的声明，故这里折的只会是
    「一侧填了、另一侧没填」的那半——把那半当成零/一是唯一不改变
    已填那侧语义的做法。
    """
    return ModifierSpec(
        kind=spec.kind,
        add=0.0 if spec.add is None else spec.add,
        mul=1.0 if spec.mul is None else spec.mul,
        scope=spec.scope,
    )


def policy_provider(world: "WorldState") -> list[Modifier]:
    """当前四轴各自选项贴出的修正（作用域通常为 COUNTRY）。

    ``source_id`` 用 ``"<轴>:<选项>"``，于是修正栈里一眼能看出这笔加成
    来自哪条轴的哪个选择。只记轴名是不够的：国策会来回改弦，
    回放时必须分得清这条修正属于改弦前还是改弦后。

    与 ERA 那个 provider 同一个道理：**只产当前选项的修正**。改弦后旧选项
    的修正下一回合重新采集时自然不再出现，不需要任何地方手工摸除。
    """
    rules = policy_rules(world)
    if rules is None or not rules.axes:
        return []
    seen_world: set[tuple] = set()
    out: list[Modifier] = []
    for country_id, state in _policy_states(world):
        for source_id, spec in policy_modifier_specs(rules, state):
            out.extend(_emit(
                (_as_emit_spec(spec),),
                source=ModifierSource.POLICY,
                source_id=source_id,
                country_id=country_id,
                seen_world=seen_world,
            ))
    return out


def legacy_provider(world: "WorldState") -> list[Modifier]:
    """已获遗产贴出的修正（作用域通常为 COUNTRY）。

    **永久生效，不随时代过期**（§7.2）：本函数既不看当前时代，
    也不看获得回合——遗产是「走过的路留下的痕迹」。

    ``ReignGoal``（本朝之志）**不产任何逐回合修正**，因此本 provider
    一行也不读它（冻结契约 §0.4.3）：本朝之志定的是四轴的**初始**位置
    与终局评判，若让它也占 ``LEGACY`` 源，「立志」就变成了「开局免费加成」。
    """
    rules = policy_rules(world)
    if rules is None or not rules.legacies:
        return []
    seen_world: set[tuple] = set()
    out: list[Modifier] = []
    for country_id, state in _policy_states(world):
        for source_id, spec in legacy_modifier_specs(rules, state):
            out.extend(_emit(
                (_as_emit_spec(spec),),
                source=ModifierSource.LEGACY,
                source_id=source_id,
                country_id=country_id,
                seen_world=seen_world,
            ))
    return out


# 键集合由契约 §2.1 冻结：四个源一个不能少。加上世界层的两个，
# ``bootstrap_registries()`` 后 ``PROVIDERS`` 恰好六个 source（文档 A §12 DoD）。
COURT_PROVIDERS: dict[ModifierSource, ModifierProvider] = {
    ModifierSource.ERA: era_provider,
    ModifierSource.TECH: tech_provider,
    ModifierSource.POLICY: policy_provider,
    ModifierSource.LEGACY: legacy_provider,
}


# ------------------------------------------------------------ §6.3 设施解锁门
def court_facility_gate(
    world: "WorldState", country_id: str, facility: "FacilityKind"
) -> bool:
    """科技视角下该国能否建这种设施。

    三条都返回 ``True``（全开，**不是退化**）：兼容模式无规则包、该国还没建账、
    规则包里没有任何科技声明解锁它。A 侧只负责在被拦时记一条
    ``BLOCK_GATE_LOCKED``，不得反过来猜是哪一门科技拦的。
    """
    rules = tech_rules(world)
    if rules is None:
        return True
    state = (getattr(world, "country_tech", None) or {}).get(country_id)
    if state is None:
        return True
    return facility_unlocked(rules, state, facility)


COURT_FACILITY_GATES: tuple = (court_facility_gate,)


def ensure_court_facility_gate() -> None:
    """把朝廷层的解锁门登进 ``domain/modifiers``；幂等，可每回合调。

    ``register_facility_gate`` 是直追加、不去重的，所以这里先按**函数同一性**
    查一遗，与 ``registry_bootstrap`` 对世界层那半的做法完全一致；否则长局下
    同一个门会被登几十次，每次建造判定都多跑几十次。

    ``reset_registries()`` 会把门清空，而 A 的 ``bootstrap_registries()`` 只会
    重登世界层那半；本函数就是朝廷层那半的重登入口。
    """
    from app.domain.modifiers import _FACILITY_GATES, register_facility_gate

    for gate in COURT_FACILITY_GATES:
        if not any(existing is gate for existing in _FACILITY_GATES):
            register_facility_gate(gate)


__all__ = [
    "COURT_FACILITY_GATES",
    "COURT_PROVIDERS",
    "court_facility_gate",
    "ensure_court_facility_gate",
    "era_provider",
    "legacy_provider",
    "policy_provider",
    "tech_provider",
]
