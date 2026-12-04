"""场景 YAML 加载器与校验器（施工文档 3.3.2 / §5 步骤 2）。

所有域校验以 ScenarioSchemaError 批量抛出（errors 字段搭载全部错误行）。
错误信息关键字与对应测试断言一一对齐，修改时需同步更新 test_scenario_loader.py。
"""
from __future__ import annotations

import collections
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.domain.constants import (
    MAX_TURNS_LIMIT,
    CourtConstants,
    EconomyConstants,
    MilitaryConstants,
    PeaceConstants,
    PoliticsConstants,
)
from app.domain.civ import HexCellOverlay
from app.domain.court import COURT_SEAT_ORDER, CourtSeat, CourtSeed
from app.domain.enums import TreatyType
from app.domain.hexgrid import hex_key
from app.domain.models import Agreement, Country, Front, Region, Simulation, War
from app.domain.ruleset import Ruleset, RulesetError, load_ruleset_by_id


class ScenarioSchemaError(ValueError):
    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors) if self.errors else "scenario invalid")


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario_id: str = Field(min_length=1)
    random_seed: int
    name: str | None = None
    description: str | None = None
    # v2.0 第二步（契约 §4.3）：规则包 id。**空串 = 整套文明层不开**，旧场景
    # 不写这个字段就是这个语义，因此默认值必须是空串而不是 None：
    # 用 None 会逐层多出一堆 ``or ""``，而那些地方总有一处会忘写。
    ruleset_id: str = ""
    # v2.0 第二步：上限抬到 MAX_TURNS_LIMIT（§6.1）。缺省仍为 None（= 用
    # ``Simulation`` 的默认 50），旧场景 YAML 零行为变化。本模块已从
    # ``constants`` 导入，不存在 ``models.py`` 那边的环依赖问题，因此直接写 ``le=``。
    max_turns: int | None = Field(default=None, ge=1, le=MAX_TURNS_LIMIT)
    countries: list[Country] = Field(min_length=1)
    regions: list[Region] = Field(min_length=1)
    treaties: list[Agreement] = Field(default_factory=list)
    # 通用初始冲突入口：压力预设可从首回合同时具备战争、前线、贸易与封锁条件。
    # 默认空列表，旧场景零行为变化。
    initial_wars: list[War] = Field(default_factory=list)
    initial_fronts: list[Front] = Field(default_factory=list)
    economy_constants: EconomyConstants
    military_constants: MilitaryConstants
    politics_constants: PoliticsConstants
    peace_constants: PeaceConstants
    # §27 第 3 步：格层战争开关（可选追加，缺省 False = 旧行为，向后兼容）。
    hex_warfare: bool = False
    # v1.36：幕僚建言开关。为 True 时提示词里保留【幕僚建言】与【幕僚告诫】两段；
    # 为 False 时两段整体不下发，模型只靠人格与局势自行判断。
    # 默认 True 是为了保住旧存档 / 旧场景的行为；新建世界的前端默认写 false。
    advisories_enabled: bool = True
    # v2.0 court (施工文档 §4.3). All three keys are optional so that an
    # untouched v1.46 scenario YAML still loads (§2.10 旧存档可读).
    # When court_enabled is true, _validate_court_seeds enforces the full
    # five-seat roster, the candidate pools and the constants block.
    court_enabled: bool = False
    courts: dict[str, CourtSeed] = Field(default_factory=dict)
    court_constants: CourtConstants | None = None
    # A2：新形式 hex_cells 上的逐格附加属性。旧形式摊平为 [q, r] 后，资源与
    # 设施位走这里交给 from_scenario / seed_cell_state。默认空，旧 YAML 零改动。
    hex_cell_overlays: dict[str, HexCellOverlay] = Field(default_factory=dict)

    @field_validator("countries")
    @classmethod
    def _unique_country_ids(cls, v: list[Country]) -> list[Country]:
        ids = [c.id for c in v]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate country ids")
        return v


class ScenarioLoadResult(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    scenario: Scenario
    warnings: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------ 域校验
def _validate_region_ids_unique(regions: list[Region]) -> list[str]:
    ids = [r.id for r in regions]
    dupes = [rid for rid, n in collections.Counter(ids).items() if n > 1]
    return [f"duplicate region id: {rid!r}" for rid in sorted(dupes)]


def _validate_adjacency_symmetric(regions: list[Region]) -> list[str]:
    by_id = {r.id: r for r in regions}
    errors: list[str] = []
    for r in regions:
        for nb in r.neighbors:
            if nb not in by_id:
                errors.append(f"region {r.id!r} neighbor {nb!r} not defined")
                continue
            if r.id not in by_id[nb].neighbors:
                errors.append(
                    f"adjacency between {r.id!r} and {nb!r} is not symmetric"
                )
    return errors


def _validate_map_connected(regions: list[Region]) -> list[str]:
    if not regions:
        return []
    by_id = {r.id: r for r in regions}
    start = regions[0].id
    seen = {start}
    queue = collections.deque([start])
    while queue:
        cur = queue.popleft()
        for nb in by_id[cur].neighbors:
            if nb in by_id and nb not in seen:
                seen.add(nb)
                queue.append(nb)
    if len(seen) != len(by_id):
        missing = sorted(set(by_id) - seen)
        return [f"map is not connected; unreachable: {missing[:5]}..."]
    return []


def _validate_capital_ownership(countries: list[Country], regions: list[Region]) -> list[str]:
    by_rid = {r.id: r for r in regions}
    errors: list[str] = []
    for c in countries:
        r = by_rid.get(c.capital_region_id)
        if r is None:
            errors.append(
                f"country {c.id!r} capital region {c.capital_region_id!r} does not exist"
            )
            continue
        if r.owner_country_id != c.id:
            errors.append(
                f"country {c.id!r} capital {r.id!r} is owned by {r.owner_country_id!r}, not {c.id!r}"
            )
    return errors


def _validate_no_initial_peace_treaty(treaties: list[Agreement]) -> list[str]:
    return [
        f"treaty type {t.type.value!r} is not allowed as an initial treaty (treaty id={t.id!r})"
        for t in treaties
        if t.type in (TreatyType.PEACE, TreatyType.CEASEFIRE)
    ]


def _validate_treaty_parties_defined(countries: list[Country], treaties: list[Agreement]) -> list[str]:
    country_ids = {c.id for c in countries}
    errors: list[str] = []
    for t in treaties:
        for p in t.parties:
            if p not in country_ids:
                errors.append(
                    f"treaty {t.id!r} party {p!r} is not a defined country"
                )
    return errors



def _validate_initial_conflicts(
    countries: list[Country],
    regions: list[Region],
    wars: list[War],
    fronts: list[Front],
) -> list[str]:
    """拒绝悬空的预置战争/前线 ID；默认空列表时无影响。"""
    country_ids = {c.id for c in countries}
    region_ids = {r.id for r in regions}
    war_ids = [w.id for w in wars]
    front_ids = [f.id for f in fronts]
    errors: list[str] = []
    if len(set(war_ids)) != len(war_ids):
        errors.append("duplicate initial war ids")
    if len(set(front_ids)) != len(front_ids):
        errors.append("duplicate initial front ids")
    by_war = {w.id: w for w in wars}
    by_front = {f.id: f for f in fronts}
    for war in wars:
        for cid in list(war.attackers) + list(war.defenders):
            if cid not in country_ids:
                errors.append(f"initial war {war.id!r} country {cid!r} is not defined")
        if set(war.attackers) & set(war.defenders):
            errors.append(f"initial war {war.id!r} has a country on both sides")
        for goal in war.war_goals:
            if goal.target_country_id not in country_ids:
                errors.append(f"initial war {war.id!r} goal country {goal.target_country_id!r} is not defined")
            if goal.target_region_id and goal.target_region_id not in region_ids:
                errors.append(f"initial war {war.id!r} goal region {goal.target_region_id!r} is not defined")
        for fid in war.front_ids:
            front = by_front.get(fid)
            if front is None:
                errors.append(f"initial war {war.id!r} front {fid!r} is not defined")
            elif front.war_id != war.id:
                errors.append(f"initial war {war.id!r} front {fid!r} points to war {front.war_id!r}")
    for front in fronts:
        war = by_war.get(front.war_id)
        if war is None:
            errors.append(f"initial front {front.id!r} war {front.war_id!r} is not defined")
            continue
        for cid in list(front.side_a_countries) + list(front.side_b_countries):
            if cid not in country_ids:
                errors.append(f"initial front {front.id!r} country {cid!r} is not defined")
        for rid in list(front.border_regions_a) + list(front.border_regions_b):
            if rid not in region_ids:
                errors.append(f"initial front {front.id!r} region {rid!r} is not defined")
        for cid in front.deployment_by_country:
            if cid not in set(war.attackers) | set(war.defenders):
                errors.append(f"initial front {front.id!r} deployment country {cid!r} is not in war")
    return errors

def _validate_fortification_only_on_capital(countries: list[Country], regions: list[Region]) -> list[str]:
    capital_ids = {c.capital_region_id for c in countries}
    return [
        f"non-capital region {r.id!r} has fortification_level={r.fortification_level} (must be 0)"
        for r in regions
        if r.id not in capital_ids and r.fortification_level > 0
    ]


def _validate_initial_war_exhaustion_zero(countries: list[Country]) -> list[str]:
    return [
        f"country {c.id!r} initial war_exhaustion={c.war_exhaustion} must be 0.0"
        for c in countries
        if c.war_exhaustion != 0.0
    ]


def _validate_region_owner_defined(countries: list[Country], regions: list[Region]) -> list[str]:
    country_ids = {c.id for c in countries}
    errors: list[str] = []
    for r in regions:
        if r.owner_country_id not in country_ids:
            errors.append(f"region {r.id!r} owner {r.owner_country_id!r} not defined")
        if r.controller_country_id not in country_ids:
            errors.append(f"region {r.id!r} controller {r.controller_country_id!r} not defined")
    return errors


def _validate_court_seeds(
    countries: list[Country],
    courts: dict[str, CourtSeed],
    court_constants: CourtConstants | None,
    court_enabled: bool,
) -> list[str]:
    """Validate the scenario's five-seat court seeds (施工文档 §4.3).

    §4.3 requires that, when ``court_enabled`` is true, every country has all
    five seats filled, every seat has at least one candidate, and the whole
    ``CourtConstants`` block is present. Error strings must name both the
    country and the seat. The section also keeps the legacy ``Country.persona``
    and cross-checks it against the sitting monarch's ``monarch_persona``.

    Args:
        countries: Countries defined by the scenario.
        courts: Mapping of ``country_id`` to its :class:`CourtSeed`.
        court_constants: Court constants block supplied by the scenario, or
            ``None`` when the scenario omits it.
        court_enabled: Whether this scenario turns the five-seat court on.

    Returns:
        A list of human-readable error strings; empty when everything passes.
        This function never raises: the caller aggregates all domain errors and
        raises :class:`ScenarioSchemaError` once, matching the other
        ``_validate_*`` helpers in this module.
    """
    errors: list[str] = []
    country_ids = {c.id for c in countries}
    personas = {c.id: c.persona for c in countries}

    # A seed for an undefined country is always a hard error, because it would
    # otherwise silently never be used.
    for cid in sorted(set(courts) - country_ids):
        errors.append(f"court seed for {cid!r} is not a defined country")

    if not court_enabled:
        return errors

    if court_constants is None:
        errors.append("court_enabled=true requires court_constants to be provided")

    for cid in sorted(country_ids):
        seed = courts.get(cid)
        if seed is None:
            errors.append(f"country {cid!r} has no court seed but court_enabled=true")
            continue

        seen_person_ids: dict[str, str] = {}
        for seat in COURT_SEAT_ORDER:
            incumbent = seed.seats.get(seat)
            if incumbent is None:
                errors.append(f"country {cid!r} seat {seat.value} has no incumbent")
            else:
                if incumbent.eligible_seat is not seat:
                    errors.append(
                        f"country {cid!r} seat {seat.value} incumbent "
                        f"{incumbent.person_id!r} is eligible for "
                        f"{incumbent.eligible_seat.value}"
                    )
                if incumbent.person_id in seen_person_ids:
                    errors.append(
                        f"country {cid!r} seat {seat.value} person "
                        f"{incumbent.person_id!r} is already used as "
                        f"{seen_person_ids[incumbent.person_id]}"
                    )
                else:
                    seen_person_ids[incumbent.person_id] = f"seat {seat.value}"
                if (
                    seat is CourtSeat.MONARCH
                    and incumbent.monarch_persona is not None
                    and incumbent.monarch_persona != personas[cid]
                ):
                    errors.append(
                        f"country {cid!r} seat {seat.value} monarch_persona does not "
                        f"match Country.persona"
                    )

            pool = seed.candidate_pool.get(seat, [])
            if not pool:
                errors.append(f"country {cid!r} seat {seat.value} has no candidate")
            for candidate in pool:
                if candidate.eligible_seat is not seat:
                    errors.append(
                        f"country {cid!r} seat {seat.value} candidate "
                        f"{candidate.person_id!r} is eligible for "
                        f"{candidate.eligible_seat.value}"
                    )
                if candidate.person_id in seen_person_ids:
                    errors.append(
                        f"country {cid!r} seat {seat.value} person "
                        f"{candidate.person_id!r} is already used as "
                        f"{seen_person_ids[candidate.person_id]}"
                    )
                else:
                    seen_person_ids[candidate.person_id] = (
                        f"candidate of seat {seat.value}"
                    )

    return errors


def validate_reign_span(max_turns: int, ruleset: Ruleset) -> list[str]:
    """一世之限跨检（D-208）：``max_turns × turn_span_years ≤ reign_span_years_max``。

    **等号允许**——刚好跑满一世是合法开局，不是越界。

    ``reign_span_years_max`` 为 ``None``（A6 之前的 ``~``）时不设限，返回空表。

    错误行同时报出**三个数**（回合数、回合跳尺度、一世上限）与算出的年数：
    只说「超了」会让调参的人不知道该动哪一个。

    本函数刻意做成**公开的纯函数**，供 API 层在拿到显式 ``max_turns`` 时直接复用：
    那条路径不经场景加载，若各自重写一遍这道公式，两处迟早会漂开——
    ``api/simulations.py`` 的 ``le=50`` 与领域层上限就是这么漂开的。
    """
    limit = ruleset.reign_span_years_max
    if limit is None:
        return []
    years = max_turns * ruleset.turn_span_years
    if years > limit:
        return [
            f"reign span exceeded: max_turns={max_turns} × "
            f"turn_span_years={ruleset.turn_span_years} = {years} years, "
            f"but ruleset {ruleset.ruleset_id!r} caps a reign at "
            f"reign_span_years_max={limit}"
        ]
    return []


def _validate_ruleset(scn: Scenario) -> list[str]:
    """加载并校验场景声明的规则包（契约 §4.3）。

    三条：
      1. ``ruleset_id`` 为空串 → 整套文明层不开，不加载、不校验、零变化。
      2. 规则包不合法 → 错误行全部平铺进 ``domain_errors``，**拒绝开局**，
         绝不静默回退到默认值：一个情节跑完才发现规则包没生效，比开局就报错贵得多。
      3. 加载成功后做一世之限跨检。
    """
    if not scn.ruleset_id:
        return []
    if not scn.court_enabled:
        return [
            f"ruleset {scn.ruleset_id!r} requires court_enabled=true; "
            "v2 step 2 cannot run without v2 step 1"
        ]
    try:
        ruleset = load_ruleset_by_id(scn.ruleset_id)
    except RulesetError as exc:
        return [f"ruleset {scn.ruleset_id!r}: {line}" for line in exc.errors]

    # 场景没钉 max_turns 时，实际跑的是 ``Simulation`` 的默认值。从模型字段直接取，
    # 不在这里再写一个 50——多一处硬编码就多一处会和领域层漂开的地方。
    effective_max_turns = scn.max_turns
    if effective_max_turns is None:
        effective_max_turns = int(Simulation.model_fields["max_turns"].default)
    return validate_reign_span(effective_max_turns, ruleset)


def _normalize_geometry(regions_raw: list[dict[str, Any]]) -> None:
    for r in regions_raw:
        geom = r.get("geometry")
        if isinstance(geom, list):
            r["geometry"] = [tuple(pt) for pt in geom]




# ------------------------------------------------------- §25.4/§25.6/§25.7 六边形坐标回填
_HEX_DIRS = [(1, 0), (1, -1), (0, -1), (-1, 0), (-1, 1), (0, 1)]
_HEX_SEED_SCALE = 3
_HEX_TARGET_CELLS = 7
_HEX_MIN_CELLS = 6


def _hex_neighbors(cell: tuple[int, int]) -> list[tuple[int, int]]:
    q, r = cell
    return [(q + dq, r + dr) for dq, dr in _HEX_DIRS]


def _hex_connected(cells: set[tuple[int, int]]) -> bool:
    if not cells:
        return False
    start = next(iter(cells))
    seen = {start}
    stack = [start]
    while stack:
        cur = stack.pop()
        for nb in _hex_neighbors(cur):
            if nb in cells and nb not in seen:
                seen.add(nb)
                stack.append(nb)
    return len(seen) == len(cells)


def _hex_spiral(max_radius: int = 64):
    """以原点为中心的六边形螺旋坐标序列（确定性）。"""
    yield (0, 0)
    for radius in range(1, max_radius):
        q, r = _HEX_DIRS[4][0] * radius, _HEX_DIRS[4][1] * radius
        for dq, dr in _HEX_DIRS:
            for _ in range(radius):
                yield (q, r)
                q += dq
                r += dr


def _place_region_seeds(
    region_ids: list[str], neighbors_map: dict[str, list[str]]
) -> dict[str, tuple[int, int]]:
    """把地区邻接图嵌入六边形坐标系：相邻地区的种子格互相靠近，保留旧地图的拓扑方位。"""
    order: list[str] = []
    visited: set[str] = set()
    for start in region_ids:
        if start in visited:
            continue
        visited.add(start)
        queue = collections.deque([start])
        while queue:
            cur = queue.popleft()
            order.append(cur)
            for nb in sorted(neighbors_map.get(cur, [])):
                if nb in neighbors_map and nb not in visited:
                    visited.add(nb)
                    queue.append(nb)

    seeds: dict[str, tuple[int, int]] = {}
    used: set[tuple[int, int]] = set()
    spiral = list(_hex_spiral())
    for rid in order:
        placed = [seeds[nb] for nb in sorted(neighbors_map.get(rid, [])) if nb in seeds]
        chosen: tuple[int, int] | None = None
        if placed:
            cq = sum(p[0] for p in placed) / len(placed)
            cr = sum(p[1] for p in placed) / len(placed)
            cands = {
                (pq + dq * _HEX_SEED_SCALE, pr + dr * _HEX_SEED_SCALE)
                for pq, pr in placed
                for dq, dr in _HEX_DIRS
            }
            for cand in sorted(cands, key=lambda c: ((c[0] - cq) ** 2 + (c[1] - cr) ** 2, c)):
                if cand not in used:
                    chosen = cand
                    break
        if chosen is None:
            for pq, pr in spiral:
                cand = (pq * _HEX_SEED_SCALE, pr * _HEX_SEED_SCALE)
                if cand not in used:
                    chosen = cand
                    break
        if chosen is None:  # 实际不可达：螺旋范围远大于地区数
            return {}
        seeds[rid] = chosen
        used.add(chosen)
    return seeds


def _grow_hex_cells(
    region_ids: list[str], seeds: dict[str, tuple[int, int]]
) -> dict[str, list[tuple[int, int]]]:
    """多源轮转 BFS 生长 + 保连通偷格，使每个地区稳定落在 §25.4 的 6~10 格区间。"""
    owner: dict[tuple[int, int], str] = {}
    cells: dict[str, set[tuple[int, int]]] = {}
    frontier: dict[str, collections.deque] = {}
    for rid in region_ids:
        seed = seeds[rid]
        owner[seed] = rid
        cells[rid] = {seed}
        frontier[rid] = collections.deque([seed])

    for _ in range(_HEX_TARGET_CELLS):
        for rid in region_ids:
            if len(cells[rid]) >= _HEX_TARGET_CELLS:
                continue
            grown = False
            while frontier[rid] and not grown:
                cur = frontier[rid][0]
                for nb in _hex_neighbors(cur):
                    if nb not in owner:
                        owner[nb] = rid
                        cells[rid].add(nb)
                        frontier[rid].append(nb)
                        grown = True
                        break
                if not grown:
                    frontier[rid].popleft()

    for _ in range(200):
        short = [rid for rid in region_ids if len(cells[rid]) < _HEX_MIN_CELLS]
        if not short:
            break
        for rid in short:
            taken = False
            for cell in sorted(cells[rid]):
                for nb in _hex_neighbors(cell):
                    if nb not in owner:
                        owner[nb] = rid
                        cells[rid].add(nb)
                        taken = True
                        break
                if taken:
                    break
            if taken:
                continue
            cands = []
            for cell in sorted(cells[rid]):
                for nb in _hex_neighbors(cell):
                    victim = owner.get(nb)
                    if victim and victim != rid and len(cells[victim]) > _HEX_MIN_CELLS:
                        if _hex_connected(cells[victim] - {nb}) and _hex_connected(
                            cells[rid] | {nb}
                        ):
                            cands.append((len(cells[victim]), victim, nb))
            if not cands:
                continue
            cands.sort(key=lambda x: (-x[0], x[1], x[2]))
            _, victim, nb = cands[0]
            cells[victim].discard(nb)
            cells[rid].add(nb)
            owner[nb] = rid

    return {rid: sorted(cells[rid]) for rid in region_ids}


def _backfill_hex_coordinates(regions_raw: list[dict[str, Any]]) -> None:
    """§25.6/§25.7：为未携带 hex_center / hex_cells 的场景自动拟合六边形坐标。

    为什么必须在加载层做：状态编译器的地区坐标参考行（_region_descriptor）与全局缩略地图
    （_build_mini_map）都以 hex_center 为开关，前端 WorldMap 也以 hex_cells 为开关。旧版生成器与
    用户上传的 YAML 都不带这两个字段，于是两边同时静默降级：地图没有六边形、提示词没有坐标与缩略地图。
    在这里回填后，任何来源的场景都能拿到坐标。

    已显式提供 hex_center 的场景（如拟合过的 default_world、前端六边形快照）一律不动。
    回填失败时静默放弃，绝不阻断场景加载。
    """
    if any(r.get("hex_center") for r in regions_raw if isinstance(r, dict)):
        return
    region_ids = [r.get("id") for r in regions_raw if isinstance(r, dict) and r.get("id")]
    if not region_ids or len(set(region_ids)) != len(region_ids):
        return
    try:
        neighbors_map: dict[str, list[str]] = {}
        for r in regions_raw:
            nbs = r.get("neighbors") or []
            neighbors_map[r["id"]] = [n for n in nbs if isinstance(n, str)]
        seeds = _place_region_seeds(region_ids, neighbors_map)
        if len(seeds) != len(region_ids):
            return
        grown = _grow_hex_cells(region_ids, seeds)
        for r in regions_raw:
            cells = grown.get(r["id"])
            if not cells:
                return
            cq = sum(c[0] for c in cells) / len(cells)
            cr = sum(c[1] for c in cells) / len(cells)
            center = min(cells, key=lambda c: (c[0] - cq) ** 2 + (c[1] - cr) ** 2)
            r["hex_center"] = [int(center[0]), int(center[1])]
            r["hex_cells"] = [[int(q), int(rr)] for q, rr in cells]
    except Exception:  # noqa: BLE001 — 坐标回填属于增强项，任何失败都不得影响场景加载
        return


_ALLOWED_HEX_CELL_KEYS = {"q", "r", "resource", "facility_slots"}


def _extract_hex_cell_overlays(
    regions_raw: list[dict[str, Any]],
) -> tuple[dict[str, HexCellOverlay], list[str]]:
    """把 hex_cells 的两种形式摊平为 [q, r]，并把新形式的附加属性提出来。

    解析必须在 loader，不在 hexgrid：加载器管格式，领域管语义（文档 A §4.3）。
    """
    overlays: dict[str, HexCellOverlay] = {}
    errors: list[str] = []
    for region in regions_raw:
        if not isinstance(region, dict):
            continue
        cells = region.get("hex_cells")
        if not cells:
            continue
        rid = region.get("id", "?")
        normalized: list[list[int]] = []
        for i, cell in enumerate(cells):
            if isinstance(cell, dict):
                extra = set(cell) - _ALLOWED_HEX_CELL_KEYS
                if extra:
                    errors.append(
                        f"region {rid!r} hex_cells[{i}] has unknown keys: "
                        f"{sorted(extra)}"
                    )
                    continue
                if "q" not in cell or "r" not in cell:
                    errors.append(
                        f"region {rid!r} hex_cells[{i}] must have q and r"
                    )
                    continue
                try:
                    q, rr = int(cell["q"]), int(cell["r"])
                except (TypeError, ValueError):
                    errors.append(
                        f"region {rid!r} hex_cells[{i}] q/r must be integers"
                    )
                    continue
                key = hex_key(q, rr)
                payload: dict[str, object] = {}
                if cell.get("resource") is not None:
                    payload["resource"] = cell["resource"]
                if cell.get("facility_slots") is not None:
                    payload["facility_slots"] = cell["facility_slots"]
                if payload and key not in overlays:
                    try:
                        overlays[key] = HexCellOverlay.model_validate(payload)
                    except ValidationError as exc:
                        errors.append(
                            f"region {rid!r} hex_cells[{i}]: {exc.errors()[0]['msg']}"
                        )
                        continue
                normalized.append([q, rr])
            elif isinstance(cell, (list, tuple)) and len(cell) >= 2:
                try:
                    normalized.append([int(cell[0]), int(cell[1])])
                except (TypeError, ValueError):
                    errors.append(
                        f"region {rid!r} hex_cells[{i}] must be [q, r]"
                    )
            else:
                errors.append(
                    f"region {rid!r} hex_cells[{i}] must be [q, r] or "
                    f"{{q, r, ...}}"
                )
        region["hex_cells"] = normalized
    return overlays, errors


def _backfill_controller(regions_raw: list[dict[str, Any]]) -> None:
    """YAML 未显式指定 controller_country_id 时，默认回填为 owner。"""
    for r in regions_raw:
        if r.get('controller_country_id') in (None, ''):
            owner = r.get('owner_country_id')
            if owner is not None:
                r['controller_country_id'] = owner

def _backfill_hex_warfare(raw: dict[str, Any]) -> None:
    """带格数据的场景默认开启格层战争（§27）。

    前端的六边形生成器与固化预设快照都不写 hex_warfare，后端默认 False，
    于是 COMBAT 退回 Region 层结算、提示词也退回地区目标——格层战争在真实
    对局里因此从未执行过。显式写了该字段的场景（default_world、用户 YAML）
    一律不动，只补没写的那些。
    """
    if "hex_warfare" in raw:
        return
    regions = raw.get("regions")
    if not isinstance(regions, list):
        return
    if any(isinstance(r, dict) and r.get("hex_cells") for r in regions):
        raw["hex_warfare"] = True


def load_scenario(path: str | Path) -> ScenarioLoadResult:
    p = Path(path)
    if not p.exists():
        raise ScenarioSchemaError([f"scenario file not found: {p}"])
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    return load_scenario_dict(raw)


def load_scenario_text(text: str) -> ScenarioLoadResult:
    return load_scenario_dict(yaml.safe_load(text))


def load_scenario_dict(raw: dict[str, Any]) -> ScenarioLoadResult:
    if not isinstance(raw, dict):
        raise ScenarioSchemaError(["scenario root must be a mapping"])
    hex_overlays: dict[str, HexCellOverlay] = {}
    hex_errors: list[str] = []
    if "regions" in raw and isinstance(raw["regions"], list):
        _normalize_geometry(raw["regions"])
        _backfill_controller(raw["regions"])
        hex_overlays, hex_errors = _extract_hex_cell_overlays(raw["regions"])
        _backfill_hex_coordinates(raw["regions"])
    _backfill_hex_warfare(raw)
    if hex_errors:
        raise ScenarioSchemaError(hex_errors)
    try:
        scn = Scenario.model_validate(raw)
    except ValidationError as exc:
        errors = [
            f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()
        ]
        raise ScenarioSchemaError(errors) from exc

    domain_errors: list[str] = []  # §D-102 fix below after validate_court_seeds
    domain_errors += _validate_region_ids_unique(scn.regions)
    domain_errors += _validate_region_owner_defined(scn.countries, scn.regions)
    domain_errors += _validate_adjacency_symmetric(scn.regions)
    domain_errors += _validate_map_connected(scn.regions)
    domain_errors += _validate_capital_ownership(scn.countries, scn.regions)
    domain_errors += _validate_no_initial_peace_treaty(scn.treaties)
    domain_errors += _validate_treaty_parties_defined(scn.countries, scn.treaties)
    domain_errors += _validate_initial_conflicts(scn.countries, scn.regions, scn.initial_wars, scn.initial_fronts)
    domain_errors += _validate_fortification_only_on_capital(scn.countries, scn.regions)
    domain_errors += _validate_initial_war_exhaustion_zero(scn.countries)
    domain_errors += _validate_court_seeds(
        scn.countries, scn.courts, scn.court_constants, scn.court_enabled
    )
    domain_errors += _validate_ruleset(scn)
    if domain_errors:
        raise ScenarioSchemaError(domain_errors)

    # §D-102: after all validation, strip courts/court_constants when court_enabled=false
    # so that scenario.courts == {} and scenario.court_constants is None,
    # even if the YAML contains these blocks for future use (seeds pre-loaded for §17.3 lift).
    # Undefined-country check in _validate_court_seeds still runs above.
    if not scn.court_enabled:
        scn = scn.model_copy(update={"courts": {}, "court_constants": None})
    if hex_overlays:
        scn = scn.model_copy(update={"hex_cell_overlays": hex_overlays})

    return ScenarioLoadResult(scenario=scn, warnings=[])


__all__ = [
    "Scenario",
    "ScenarioLoadResult",
    "ScenarioSchemaError",
    "load_scenario",
    "load_scenario_dict",
    "load_scenario_text",
    "validate_reign_span",
]
