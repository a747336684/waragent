"""字段可见性登记表（冻结契约 §4.5、§八.3）。

机制由 A1 冻结，**但表拆成两半**：世界层字段在本文件登记（A 独占），
朝廷层字段在 ``domain/visibility_court.py`` 登记（A1 交空桩，此后 B 独占）。
拆开的理由：A 独占文件里不能出现 policy / legacy 字样，连字符串字面量也不行
（§2.3）；一张大表必然逼着 A 去写 B 的字段名。

**默认拒绔**：并集里没有的字段，任何席位都看不到。``visible_to()`` 对未登记
字段返回 ``False``，**不抛异常也不放行**。抛异常会让一个新字段把整局搞崩，
放行则会让情报体系静默漏水——两者都不可接受，所以选“看不见但不炋”。

路径形状固定为 ``"<容器名>.<字段名>"``，**不含 dict 键**——一条登记覆盖该容器的
全部实例。字段名必须与模型里的真实字段逐字一致（是 ``base_yields``，不是 ``yields``）。

A 可以 import ``domain/court.py`` 取 ``CourtSeat``：席位枚举第一步已冻结，且它不是
文明层概念，不在 §2.3 的禁止范围内（§4.5 末条明文允许）。
"""
from __future__ import annotations

from app.domain.court import CourtSeat

_MONARCH = CourtSeat.MONARCH
_WAR = CourtSeat.WAR_MINISTER
_FINANCE = CourtSeat.FINANCE_MINISTER
_FOREIGN = CourtSeat.FOREIGN_MINISTER
_INTERIOR = CourtSeat.INTERIOR_MINISTER

# 全局登记表（两半共用一个，``all_registered()`` 返回并集）。
_REGISTRY: dict[str, frozenset[CourtSeat]] = {}


# ------------------------------------------------------------------ 世界层登记
# [自行决断 D-122] 席位分配的依据：“谁需要它才能尽职”。四位大臣各只得到自己
# 职责范围内的字段；君主全看得见（他要在四奏报之上做裁断）。漏登记比多登记危险：
# 多登记会被 B 的 test_court_civ_views 拈出来，漏登记只会让提示词静默少一行。
CIV_VISIBILITY: dict[str, frozenset[CourtSeat]] = {
    # ---- cell_state（CellState）
    "cell_state.cell_key": frozenset({_WAR, _FINANCE, _INTERIOR, _MONARCH}),
    "cell_state.base_yields": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "cell_state.resource": frozenset({_WAR, _FINANCE, _INTERIOR, _MONARCH}),
    "cell_state.facility_slots": frozenset({_INTERIOR, _MONARCH}),
    "cell_state.facilities": frozenset({_WAR, _FINANCE, _INTERIOR, _MONARCH}),
    "cell_state.population": frozenset({_INTERIOR, _MONARCH}),
    "cell_state.unrest": frozenset({_INTERIOR, _MONARCH}),
    # ---- works_queue（WorksOrder）建设是内政的活，钱是财政的活
    "works_queue.order_id": frozenset({_INTERIOR, _MONARCH}),
    "works_queue.country_id": frozenset({_INTERIOR, _MONARCH}),
    "works_queue.facility": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "works_queue.cell_key": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "works_queue.priority": frozenset({_INTERIOR, _MONARCH}),
    "works_queue.status": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "works_queue.industry_required": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "works_queue.industry_invested": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "works_queue.started_turn": frozenset({_INTERIOR, _MONARCH}),
    "works_queue.blocked_reason": frozenset({_INTERIOR, _MONARCH}),
    # ---- trade_routes（TradeRoute）贸易是财政 + 外务；封锁可行性是军务
    "trade_routes.route_id": frozenset({_WAR, _FINANCE, _FOREIGN, _MONARCH}),
    "trade_routes.pair_key": frozenset({_WAR, _FINANCE, _FOREIGN, _MONARCH}),
    "trade_routes.path_cell_keys": frozenset({_WAR, _FINANCE, _FOREIGN, _MONARCH}),
    "trade_routes.status": frozenset({_WAR, _FINANCE, _FOREIGN, _MONARCH}),
    "trade_routes.base_value": frozenset({_FINANCE, _FOREIGN, _MONARCH}),
    "trade_routes.blocked_by": frozenset({_WAR, _FINANCE, _FOREIGN, _MONARCH}),
    # ---- blockades（BlockadeMark）
    "blockades.cell_key": frozenset({_WAR, _FINANCE, _FOREIGN, _MONARCH}),
    "blockades.by_country_id": frozenset({_WAR, _FINANCE, _FOREIGN, _MONARCH}),
    "blockades.turn": frozenset({_WAR, _FINANCE, _FOREIGN, _MONARCH}),
    # ---- civ_allocation（CivAllocation）拨付是财政与内政的共同语言
    "civ_allocation.turn": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "civ_allocation.works_gold": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "civ_allocation.research_gold": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "civ_allocation.research_share": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "civ_allocation.grant_basis": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    # ---- score_facts（ScoreFacts）计分 DTO，不是 WorldState 容器
    "score_facts.country_id": frozenset({_WAR, _FINANCE, _FOREIGN, _INTERIOR, _MONARCH}),
    "score_facts.territory": frozenset({_WAR, _FINANCE, _INTERIOR, _MONARCH}),
    "score_facts.development": frozenset({_FINANCE, _INTERIOR, _MONARCH}),
    "score_facts.economy": frozenset({_FINANCE, _MONARCH}),
    "score_facts.total": frozenset({_WAR, _FINANCE, _FOREIGN, _INTERIOR, _MONARCH}),
    "score_facts.rank": frozenset({_WAR, _FINANCE, _FOREIGN, _INTERIOR, _MONARCH}),
}


def register_visibility(field_path: str, seats: frozenset[CourtSeat]) -> None:
    """登记一个字段路径的可见席位集。

    同一路径重复登记且席位集不同时报错（两方撞车，必须有人让步）；
    席位集相同时幂等，以便 ``bootstrap_registries()`` 可重入（§2.5）。
    """
    if not field_path:
        raise ValueError("field_path must not be empty")
    if "." not in field_path:
        raise ValueError(
            f"field_path {field_path!r} must be shaped '<container>.<field>' (契约 §4.5)"
        )
    seats = frozenset(seats)
    existing = _REGISTRY.get(field_path)
    if existing is not None and existing != seats:
        raise ValueError(
            f"field_path {field_path!r} already registered with "
            f"{sorted(s.value for s in existing)}, cannot re-register with "
            f"{sorted(s.value for s in seats)}"
        )
    _REGISTRY[field_path] = seats


def visible_to(field_path: str, seat: CourtSeat) -> bool:
    """该席位能否看见该字段。**未登记 → ``False``**，不抛异常、不放行。"""
    return seat in _REGISTRY.get(field_path, frozenset())


def all_registered() -> dict[str, frozenset[CourtSeat]]:
    """两半的**并集**，按字段路径字典序。"""
    return {k: _REGISTRY[k] for k in sorted(_REGISTRY)}


def register_world_layer_visibility() -> None:
    """登记世界层全部字段。由 ``bootstrap_registries()`` 调用，幂等。"""
    for field_path, seats in CIV_VISIBILITY.items():
        register_visibility(field_path, seats)


def _reset_visibility() -> None:
    """清空登记表。仅供 ``reset_registries()`` 调用（§2.5 测试隔离）。"""
    _REGISTRY.clear()


__all__ = [
    "CIV_VISIBILITY",
    "all_registered",
    "register_visibility",
    "register_world_layer_visibility",
    "visible_to",
]
