"""场景领域不变量校验（施工文档第 4 节与步骤 2）。

所有校验均为**纯函数**：输入 :class:`Scenario`，返回人类可读错误字符串列表。
列表为空则场景合法。不得自行修改场景内容。

覆盖施工文档步骤 2 列举的 6 类非法：
1. 重复 ID（国家、地区、条约）
2. 邻接非双向对称
3. 断裂地图（不连通）
4. 非法初始条约（参与方不存在 / 字数不对 / 重复）
5. 首都归属（region 不存在 / owner 非本国）
6. `geometry` 顶点数 <3（已在 Region 模型层拦住，本层再作冗余历史日志）

额外校验（避免后续步骤陷入隐性错误）：
- 地区 `owner_country_id` 必须指向已定义国家
- 已写入的 `controller_country_id` 必须指向已定义国家
- `neighbors` 引用的 region ID 必须存在
- `capital_region_id` 必须存在 且 owner == 本国
- initial `war_exhaustion == 0`（施工文档 11.13）——作为硬不变量
- initial `fortification_level`：首都只能为 0 或 1，非首都必须为 0（施工文档 11.13）
"""
from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

from app.domain.enums import TreatyType

if TYPE_CHECKING:
    from app.scenarios.loader import Scenario


def validate_scenario(scenario: "Scenario") -> list[str]:
    """运行全部领域不变量校验。

    :param scenario: 已通过 Pydantic 类型校验的场景对象。
    :returns: 错误字符串列表（可为空）。不抛异常。
    """
    errors: list[str] = []
    errors += _check_duplicate_ids(scenario)
    errors += _check_region_country_refs(scenario)
    errors += _check_capital_ownership(scenario)
    errors += _check_neighbor_refs_and_symmetry(scenario)
    errors += _check_map_connectivity(scenario)
    errors += _check_geometry_vertex_count(scenario)
    errors += _check_initial_treaties(scenario)
    errors += _check_initial_hard_invariants(scenario)
    return errors


# ------------------------------------------------------------------ 1. 重复 ID
def _check_duplicate_ids(scn: "Scenario") -> list[str]:
    errs: list[str] = []
    seen: set[str] = set()
    for c in scn.countries:
        if c.id in seen:
            errs.append(f"duplicate country id: {c.id!r}")
        seen.add(c.id)
    seen_r: set[str] = set()
    for r in scn.regions:
        if r.id in seen_r:
            errs.append(f"duplicate region id: {r.id!r}")
        seen_r.add(r.id)
    seen_t: set[str] = set()
    for t in scn.treaties:
        if t.id in seen_t:
            errs.append(f"duplicate treaty id: {t.id!r}")
        seen_t.add(t.id)
    return errs


# ------------------------------------------------------------------ owner / controller 指向
def _check_region_country_refs(scn: "Scenario") -> list[str]:
    errs: list[str] = []
    country_ids = {c.id for c in scn.countries}
    for r in scn.regions:
        if r.owner_country_id not in country_ids:
            errs.append(f"region {r.id!r} owner_country_id {r.owner_country_id!r} is not a defined country")
        if r.controller_country_id is not None and r.controller_country_id not in country_ids:
            errs.append(
                f"region {r.id!r} controller_country_id {r.controller_country_id!r} is not a defined country"
            )
    return errs


# ------------------------------------------------------------------ 5. 首都归属
def _check_capital_ownership(scn: "Scenario") -> list[str]:
    errs: list[str] = []
    region_by_id = {r.id: r for r in scn.regions}
    for c in scn.countries:
        cap = region_by_id.get(c.capital_region_id)
        if cap is None:
            errs.append(f"country {c.id!r} capital_region_id {c.capital_region_id!r} does not exist")
            continue
        if cap.owner_country_id != c.id:
            errs.append(
                f"country {c.id!r} capital {cap.id!r} is owned by {cap.owner_country_id!r}, not {c.id!r}"
            )
    return errs


# ------------------------------------------------------------------ 2. 邻接引用 & 对称
def _check_neighbor_refs_and_symmetry(scn: "Scenario") -> list[str]:
    errs: list[str] = []
    region_by_id = {r.id: r for r in scn.regions}
    for r in scn.regions:
        for nid in r.neighbors:
            if nid not in region_by_id:
                errs.append(f"region {r.id!r} neighbor {nid!r} does not exist")
                continue
            back = region_by_id[nid].neighbors
            if r.id not in back:
                errs.append(
                    f"adjacency not symmetric: {r.id!r} lists {nid!r}, but {nid!r} does not list {r.id!r}"
                )
    return errs


# ------------------------------------------------------------------ 3. 地图连通
def _check_map_connectivity(scn: "Scenario") -> list[str]:
    if not scn.regions:
        return []
    graph: dict[str, list[str]] = {r.id: [n for n in r.neighbors if n in {x.id for x in scn.regions}] for r in scn.regions}
    start = scn.regions[0].id
    visited: set[str] = {start}
    q: deque[str] = deque([start])
    while q:
        node = q.popleft()
        for nb in graph.get(node, []):
            if nb not in visited:
                visited.add(nb)
                q.append(nb)
    missing = sorted({r.id for r in scn.regions} - visited)
    if missing:
        return [f"map is not connected; {len(missing)} unreachable region(s) starting from {start!r}: {missing}"]
    return []


# ------------------------------------------------------------------ 6. geometry 顶点数
def _check_geometry_vertex_count(scn: "Scenario") -> list[str]:
    # Region 模型已校验 min_length=3；此处为防御性冗余。
    errs: list[str] = []
    for r in scn.regions:
        if len(r.geometry) < 3:
            errs.append(f"region {r.id!r} geometry has {len(r.geometry)} vertices, need >= 3")
    return errs


# ------------------------------------------------------------------ 4. 初始条约
def _check_initial_treaties(scn: "Scenario") -> list[str]:
    errs: list[str] = []
    country_ids = {c.id for c in scn.countries}
    for t in scn.treaties:
        # 不得包含重复参与方
        if len(t.parties) != len(set(t.parties)):
            errs.append(f"treaty {t.id!r} has duplicate parties: {t.parties}")
        # 参与方必须存在
        for p in t.parties:
            if p not in country_ids:
                errs.append(f"treaty {t.id!r} party {p!r} is not a defined country")
        # 施工文档 3.2.4 / 11.13 初始不允许 PEACE / CEASEFIRE
        if t.type in (TreatyType.PEACE, TreatyType.CEASEFIRE):
            errs.append(
                f"treaty {t.id!r} type {t.type.value} is not allowed as an initial treaty"
            )
        # start_turn 为 0
        if t.start_turn != 0:
            errs.append(f"initial treaty {t.id!r} must have start_turn == 0 (got {t.start_turn})")
    return errs


# ------------------------------------------------------------------ 初始硬不变量（11.13）
def _check_initial_hard_invariants(scn: "Scenario") -> list[str]:
    errs: list[str] = []
    capitals = {c.capital_region_id for c in scn.countries}
    for c in scn.countries:
        if c.war_exhaustion != 0.0:
            errs.append(f"country {c.id!r} initial war_exhaustion must be 0.0, got {c.war_exhaustion}")
        if c.manpower_mobilized != 0:
            errs.append(f"country {c.id!r} initial manpower_mobilized must be 0, got {c.manpower_mobilized}")
    for r in scn.regions:
        if r.id in capitals:
            if r.fortification_level not in (0, 1):
                errs.append(
                    f"capital region {r.id!r} initial fortification_level must be 0 or 1, got {r.fortification_level}"
                )
        else:
            if r.fortification_level != 0:
                errs.append(
                    f"non-capital region {r.id!r} initial fortification_level must be 0, got {r.fortification_level}"
                )
        if r.occupation_turns != 0:
            errs.append(f"region {r.id!r} initial occupation_turns must be 0, got {r.occupation_turns}")
    return errs


__all__ = ["validate_scenario"]
