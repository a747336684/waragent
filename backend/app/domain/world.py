"""WorldState：引擎内部下发给各步骤的完整世界真值（快照也以此序列化）。"""
from __future__ import annotations

import copy
from collections import deque

from pydantic import BaseModel, ConfigDict, Field

from app.domain.civ import (
    BlockadeMark,
    CellState,
    CivAllocation,
    ReignGoalResult,
    TradeRoute,
    WorksOrder,
    seed_cell_state,
)
from app.domain.constants import (
    CourtConstants,
    EconomyConstants,
    MilitaryConstants,
    PeaceConstants,
    PoliticsConstants,
)
from app.domain.court import COURT_SEAT_ORDER, CourtPerson, CourtSeat, CourtSeatState, CourtState
from app.domain.enums import TreatyType, WarStatus
from app.domain.execution import DeferredDomesticEffect
from app.domain.hexgrid import (
    HexCell,
    build_hex_grid,
    connected_component,
    distribute_troops,
    grid_neighbors,
    hex_key,
    iter_border_cells,
)
from app.domain.legacy_policy import CountryPolicyState
from app.domain.modifiers import ModifierClampEvent
from app.domain.models import (
    Agreement,
    Country,
    Front,
    IntelEstimate,
    Proposal,
    Region,
    Simulation,
    War,
)
from app.domain.relations_ledger import RelationLedger
from app.domain.tech import CountryTechState


def _courts_from_seeds(
    seeds: dict,
    court_constants,
) -> "dict[str, CourtState]":
    """§D-103 (Commit 10): 从 CourtSeed 字典构建初始 CourtState 字典。

    每席信任值使用 court_constants.trust.initial 初始化。
    当 seeds 为空或 court_constants 为 None 时返回 {}。
    """
    if not seeds or court_constants is None:
        return {}
    initial_trust: float = getattr(
        getattr(court_constants, "trust", None), "initial", 0.5
    )
    result: dict[str, CourtState] = {}
    for country_id, seed in seeds.items():
        seat_states: dict[CourtSeat, CourtSeatState] = {}
        for seat in COURT_SEAT_ORDER:
            incumbent: CourtPerson = seed.seats[seat]
            seat_states[seat] = CourtSeatState(
                incumbent=incumbent.model_copy(deep=True),
                trust=initial_trust,
                tenure_turns=0,
                private_memories=[],
                pending_predictions=[],
                last_readback=None,
            )
        candidate_pool = {
            seat: [p.model_copy(deep=True) for p in persons]
            for seat, persons in seed.candidate_pool.items()
        }
        result[country_id] = CourtState(
            country_id=country_id,
            seats=seat_states,
            candidate_pool=candidate_pool,
        )
    return result


class WorldState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    simulation: Simulation
    countries: dict[str, Country] = Field(default_factory=dict)
    regions: dict[str, Region] = Field(default_factory=dict)
    wars: dict[str, War] = Field(default_factory=dict)
    fronts: dict[str, Front] = Field(default_factory=dict)
    proposals: dict[str, Proposal] = Field(default_factory=dict)
    agreements: dict[str, Agreement] = Field(default_factory=dict)
    intel_estimates: list[IntelEstimate] = Field(default_factory=list)
    # §27.1 v1.3 第 1 步：六边形网格地基。键为 "q,r"。
    # 本步中它是由 regions.hex_cells 派生的只读索引，尚无引擎消费者；
    # 旧快照缺该字段时默认为空字典，反序列化不会失败。
    hex_grid: dict[str, HexCell] = Field(default_factory=dict)
    # §27 第 3 步：格层战争开关。默认 False（旧行为）；场景 YAML 设
    # hex_warfare: true 后 COMBAT 阶段改走逐格结算。旧快照缺该字段默认为 False。
    hex_warfare: bool = False
    # v1.36：幕僚建言开关（世界级）。旧快照缺该字段时默认 True = 旧行为。
    advisories_enabled: bool = True

    # —— v2.0 五席朝廷（施工文档 §4.2 / §13.4）。
    # §4.2：朝廷语义上挂在国家身上，实现上放在 WorldState.courts[country_id]，
    # 避免 Country.model_dump() 把执念与候补池泄漏给 /state。
    # §13.4：旧 payload 缺这三个字段时补 {} / [] / 0，旧快照仍可读。
    courts: dict[str, CourtState] = Field(default_factory=dict)
    deferred_domestic_effects: list[DeferredDomesticEffect] = Field(default_factory=list)
    court_schema_version: int = Field(default=0, ge=0)
    # §17.1：court_enabled=false 完全走 v1.46 单领袖路径。旧快照缺该字段默认 False。
    court_enabled: bool = False
    # §2.9：新数值不写死在引擎，全部来自 CourtConstants。court_enabled=false 时可为 None。
    court_constants: CourtConstants | None = None

    # —— v2.0 第二步 · 世界层十一个新容器（冻结契约 §4.2）。三条纪律：
    #   1. 字段名逐字冻结——两侧的快照读写与奏报渲染全靠它对齐；
    #   2. 全部给默认值——旧快照缺这些键时反序列化不得失败（§13.4 的老规矩）；
    #   3. ``ruleset_id`` 为空字符串即「本步全部关闭」，引擎走 v1 旧路径（§4.3）。
    ruleset_id: str = ""
    world_schema_version: int = Field(default=0, ge=0)
    # 一回合代表多少年。人口增长、建设工期、君主寿命全按它换算，
    # 使「回合」与「年」彻底解耦（§6.1）。gt=0：零年回合会让一切速率除零。
    turn_span_years: float = Field(default=1.0, gt=0.0)

    # 世界层五个容器（A 独占写入）
    cell_state: dict[str, CellState] = Field(default_factory=dict)
    works_queue: dict[str, list[WorksOrder]] = Field(default_factory=dict)
    trade_routes: list[TradeRoute] = Field(default_factory=list)
    blockades: dict[str, BlockadeMark] = Field(default_factory=dict)
    civ_allocation: dict[str, CivAllocation] = Field(default_factory=dict)

    # 朝廷层三个容器（B 独占写入）。A 侧只做容器声明与快照落地，
    # 一行不读、一行不写——这是 §2.3 层间边界的唯一例外（仅类型引用）。
    country_tech: dict[str, CountryTechState] = Field(default_factory=dict)
    country_policy: dict[str, CountryPolicyState] = Field(default_factory=dict)
    relation_ledger: dict[str, RelationLedger] = Field(default_factory=dict)

    # D-215/D-218：跨层只读的中立终局结果与当前回合 clamp 审计记录。
    reign_goal_results: dict[str, ReignGoalResult] = Field(default_factory=dict)
    modifier_clamp_events: list[ModifierClampEvent] = Field(default_factory=list)

    economy_constants: EconomyConstants
    military_constants: MilitaryConstants
    politics_constants: PoliticsConstants
    peace_constants: PeaceConstants

    @classmethod
    def from_scenario(cls, simulation: Simulation, scenario) -> "WorldState":
        countries = {c.id: c.model_copy(deep=True) for c in scenario.countries}
        regions = {r.id: r.model_copy(deep=True) for r in scenario.regions}
        agreements = {a.id: a.model_copy(deep=True) for a in scenario.treaties}
        world = cls(
            simulation=simulation,
            countries=countries,
            regions=regions,
            hex_grid=build_hex_grid(regions.values()),
            # 预置冲突用于压力世界；旧场景缺字段时仍为空。
            wars={item.id: item.model_copy(deep=True) for item in (getattr(scenario, "initial_wars", None) or [])},
            fronts={item.id: item.model_copy(deep=True) for item in (getattr(scenario, "initial_fronts", None) or [])},
            proposals={},
            agreements=agreements,
            intel_estimates=[],
            economy_constants=scenario.economy_constants.model_copy(deep=True),
            military_constants=scenario.military_constants.model_copy(deep=True),
            politics_constants=scenario.politics_constants.model_copy(deep=True),
            peace_constants=scenario.peace_constants.model_copy(deep=True),
            hex_warfare=getattr(scenario, "hex_warfare", False),
            advisories_enabled=getattr(scenario, "advisories_enabled", True),
            # §4.3 / §17.1 / §D-103 (Commit 10)：开关与常量从场景镜像过来。
            # §D-103: 当 court_enabled=true 时，从 CourtSeed 初始化每国 CourtState。
            # trust 初始值来自 court_constants；court_enabled=false 时 courts 保持为 {}。
            court_enabled=getattr(scenario, "court_enabled", False),
            court_constants=(
                scenario.court_constants.model_copy(deep=True)
                if getattr(scenario, "court_constants", None) is not None
                else None
            ),
            courts=_courts_from_seeds(
                getattr(scenario, "courts", {}) or {},
                getattr(scenario, "court_constants", None),
            ) if getattr(scenario, "court_enabled", False) else {},
            # §4.2 / §4.3：三个标量从场景镜像过来，ruleset_id 为空即全部关闭。
            # 八个容器一律留空默认值：开局状态由 loader 与 A2 逐格产出填，
            # 此处不预先塞任何东西，以保证 ruleset_id="" 时与 v1 逐字节一致。
            ruleset_id=getattr(scenario, "ruleset_id", "") or "",
            world_schema_version=getattr(scenario, "world_schema_version", 0) or 0,
            turn_span_years=getattr(scenario, "turn_span_years", 1.0) or 1.0,
        )
        if world.ruleset_id:
            seed_cell_state(
                world, getattr(scenario, "hex_cell_overlays", None) or {}
            )
        return world

    # ------------------------------------------------ §27.1 六边形网格访问器
    def hex_at(self, q: int, r: int) -> HexCell | None:
        return self.hex_grid.get(hex_key(q, r))

    def hex_neighbors_of(self, cell: HexCell) -> list[HexCell]:
        return grid_neighbors(self.hex_grid, cell)

    def region_hexes(self, region_id: str) -> list[HexCell]:
        return [c for c in self.hex_grid.values() if c.region_id == region_id]

    def controlled_hexes(self, country_id: str) -> list[HexCell]:
        """按**实际控制**返回格子，与 §26 计分的口径一致。"""
        return [
            c for c in self.hex_grid.values() if c.controller_country_id == country_id
        ]

    def border_hexes(self, country_id: str) -> list[HexCell]:
        return list(iter_border_cells(self.hex_grid, country_id))

    def capital_hexes(self, country_id: str) -> list[HexCell]:
        return [
            c
            for c in self.hex_grid.values()
            if c.is_region_capital and c.controller_country_id == country_id
        ]

    def supplied_hexes(self, country_id: str) -> set[str]:
        """从本国首府格出发、经连续友方格可达的格集合。

        第 5 步「补给线」会拿它回写 ``HexCell.supplied``；本步只提供计算，
        不回写，以保证零行为变化。
        """
        starts = [c.key for c in self.capital_hexes(country_id)]
        return connected_component(
            self.hex_grid,
            starts,
            lambda c: c.controller_country_id == country_id,
        )

    def sync_hex_supply_state(self) -> None:
        """§27 第 5 步「补给线」：把连通性回写到 ``HexCell.supplied``。

        对每个在网格上有控制格的国家，计算「从本国首府格出发、经连续友方格
        可达」的格集合（复用 ``supplied_hexes``），集合内的己方控制格标记为
        ``supplied=True``，集合外（断补，含首府本身已丢失的极端情况——此时
        ``supplied_hexes`` 返回空集，本国所有控制格都会被标记为断补）标记为
        ``supplied=False``。只读写本国控制格，国与国之间互不影响。
        """
        if not self.hex_grid:
            return
        country_ids = {c.controller_country_id for c in self.hex_grid.values()}
        for cid in sorted(country_ids):
            reachable = self.supplied_hexes(cid)
            for cell in self.controlled_hexes(cid):
                cell.supplied = cell.key in reachable

    # v1.38：按“距本国边境几格”给控制格分配驻军权重。
    # 前线 0 格 / 1 格 / 2 格 / 更深的内陆，权重 30 : 12 : 5 : 2，
    # 因此边境格的驻军典型上是内陆格的 15 倍，而不是旧版的“到处一样多”。
    _HEX_DEPTH_WEIGHTS: tuple[int, ...] = (30, 12, 5, 2)
    # 与交战国相邻的边境格再翻倍（热点比和平边境更密）。
    _HEX_HOSTILE_MULT: int = 2
    # 首府格的下限权重，保证后方首府不会被抽成空城。
    _HEX_CAPITAL_MIN_WEIGHT: int = 8

    def hex_garrison_weights(
        self, country_id: str, cells: list[HexCell]
    ) -> dict[str, int]:
        """驻军分布权重：越靠前线越重，越往后方越轻。

        旧版只区分“首府格 / 边境格权重 2、其余 1”，且边境格在大多数局面下
        就是一国控制格的一大半，所以最终结果几乎是均摊——前线与腾里的
        驻军看上去一样多。现在先找出边境格（至少一个邻格不归本国控制），
        再在本国控制区内做 BFS 得到“边境纵深”，按纵深分档降权。

        硬约束与旧版一致：纯计算（不改世界状态）、完全确定性、每格权重 >= 1
        （否则 distribute_troops 的守恒会把兵力挤到别处）。
        """
        if not cells:
            return {}
        enemies = self.active_war_enemies(country_id)
        own_keys = {c.key for c in cells}
        # 1) 边境格：1 = 和平边境，2 = 与交战国接壤
        frontier: dict[str, int] = {}
        for cell in cells:
            level = 0
            for nb in self.hex_neighbors_of(cell):
                if nb.controller_country_id == country_id:
                    continue
                level = max(level, 2 if nb.controller_country_id in enemies else 1)
            if level:
                frontier[cell.key] = level
        # 2) 从所有边境格同时出发的多源 BFS（仅经本国控制格传播）
        depth: dict[str, int] = {k: 0 for k in sorted(frontier)}
        queue: deque[str] = deque(depth)
        while queue:
            key = queue.popleft()
            cell = self.hex_grid.get(key)
            if cell is None:
                continue
            for nb in self.hex_neighbors_of(cell):
                if nb.key in depth or nb.key not in own_keys:
                    continue
                depth[nb.key] = depth[key] + 1
                queue.append(nb.key)
        # 3) 纵深 -> 权重
        last = self._HEX_DEPTH_WEIGHTS[-1]
        weights: dict[str, int] = {}
        for cell in cells:
            d = depth.get(cell.key)
            if d is None:
                # 完全包在内部、没有边境可达（例如已控全图）
                w = last
            else:
                w = self._HEX_DEPTH_WEIGHTS[min(d, len(self._HEX_DEPTH_WEIGHTS) - 1)]
            if frontier.get(cell.key) == 2:
                w *= self._HEX_HOSTILE_MULT
            if cell.is_region_capital:
                w = max(w, self._HEX_CAPITAL_MIN_WEIGHT)
            weights[cell.key] = max(1, int(w))
        return weights

    def hex_garrison_projection(self, country_id: str) -> dict[str, int]:
        """§27 第 2 步：把兵力账本（mobilized 池 / region.garrison / front 部署）
        投影到六边形格子。

        三条硬约束：
        1. **守恒**：投影总量 == manpower_mobilized——驻军是已动员兵力的空间分布，
           不是新增量，不造兵也不丢兵；
        2. **只落本国控制格**；
        3. **确定性**：同一状态两次投影逐格相同。

        与第 1 步同原则：本步只计算、**不回写** ``HexCell.garrison``，战斗、
        占领、计分仍全部跑在 Region 层，零行为变化。第 3 步才会让格子驻军
        成为权威数据源。
        """
        country = self.countries.get(country_id)
        if country is None or not self.hex_grid:
            return {}
        projection: dict[str, int] = {}

        def _add(dist: dict[str, int]) -> None:
            for key, value in dist.items():
                if value:
                    projection[key] = projection.get(key, 0) + value

        # 1) 前线部署 → 该前线本国一侧边境地区的控制格；与敌接壤格权重 3，其余 1。
        deployed = 0
        for front in self.fronts.values():
            troops = front.deployment_by_country.get(country_id, 0)
            if troops <= 0:
                continue
            if country_id in front.side_a_countries:
                region_ids = list(front.border_regions_a)
            elif country_id in front.side_b_countries:
                region_ids = list(front.border_regions_b)
            else:
                continue
            deployed += troops
            enemy = (set(front.side_a_countries) | set(front.side_b_countries)) - {
                country_id
            }
            cells = [
                c
                for rid in region_ids
                for c in self.region_hexes(rid)
                if c.controller_country_id == country_id
            ]
            if not cells:
                # 边境地区全丢时退化为全国控制格均摊，保住守恒。
                cells = self.controlled_hexes(country_id)
            # v1.38：接敌格从 3 提到 8，其余格也不再一律为 1，
            # 改用纵深权重，使部署兵力真正堆在接触线而不是洪在整个边境地区。
            depth_w = self.hex_garrison_weights(country_id, cells)
            weights = {}
            for c in cells:
                touches_enemy = any(
                    nb.controller_country_id in enemy
                    for nb in self.hex_neighbors_of(c)
                )
                base = depth_w.get(c.key, 1)
                weights[c.key] = base * 8 if touches_enemy else base
            _add(distribute_troops(troops, weights))

        # 2) 地区驻军（和平期前沿部署）→ 该地区本国控制格；首府格权重 2，其余 1。
        garrisoned = 0
        for region in self.regions.values():
            if region.garrison <= 0 or region.controller_country_id != country_id:
                continue
            cells = [
                c
                for c in self.region_hexes(region.id)
                if c.controller_country_id == country_id
            ]
            if not cells:
                continue  # 地区已无本国控制格，驻军落回余量池
            garrisoned += region.garrison
            # v1.38：旧版在地区内只看首府格（权重 2 : 1），同一地区的边境格
            # 与腾里格拿到一模一样的驻军；现在改成按边境纵深分配。
            _add(
                distribute_troops(
                    region.garrison,
                    self.hex_garrison_weights(country_id, cells),
                )
            )

        # 3) 未投入余量 → 全部控制格；首府格与边境格权重 2，内陆 1。
        reserve = country.manpower_mobilized - deployed - garrisoned
        if reserve > 0:
            # v1.38：旧版首府格与边境格都是权重 2、其余 1——而一国的控制格里
            # 边境格往往就占一半以上，所以前线与后方实际上差不多，前端看起来
            # 就是“每格驻军一样”。现在改成 30/12/5/2 的纵深梯度。
            _add(
                distribute_troops(
                    reserve,
                    self.hex_garrison_weights(
                        country_id, self.controlled_hexes(country_id)
                    ),
                )
            )
        return projection

    def controlled_regions(self, country_id: str) -> list[Region]:
        return [r for r in self.regions.values() if r.controller_country_id == country_id]

    def owned_regions(self, country_id: str) -> list[Region]:
        return [r for r in self.regions.values() if r.owner_country_id == country_id]

    def active_trade_partners(self, country_id: str) -> list[str]:
        partners: list[str] = []
        for ag in self.agreements.values():
            if ag.type is not TreatyType.TRADE or not ag.active:
                continue
            if country_id not in ag.parties:
                continue
            for p in ag.parties:
                if p != country_id:
                    partners.append(p)
        return partners

    def is_country_active(self, country_id: str) -> bool:
        """该国是否仍在局中（存在且未被标记 eliminated）。

        v1.23 收尾（§35.5 第 1 条）：出局判定本身在 engine.elimination，
        但「谁还算个对手」这个问题 agents 层（状态编译器、校验器）也要问。
        把判据放在 domain 层，可以让两边共用同一口径，而不用让 agents
        去 import app.engine（后者的包初始化会拉起编排器链路，模块级引入会成环）。
        """
        country = self.countries.get(country_id)
        if country is None:
            return False
        return not getattr(country, "eliminated", False)

    def active_country_ids(self) -> list[str]:
        """仍在局中的国家 ID，字典序（确定性）。"""
        return [cid for cid in sorted(self.countries.keys()) if self.is_country_active(cid)]

    def active_war_enemies(self, country_id: str) -> set[str]:
        enemies: set[str] = set()
        for war in self.wars.values():
            if war.status is not WarStatus.ACTIVE:
                continue
            if country_id in war.attackers:
                enemies |= set(war.defenders)
            elif country_id in war.defenders:
                enemies |= set(war.attackers)
        return enemies

    def deep_copy(self) -> "WorldState":
        return copy.deepcopy(self)


__all__ = ["WorldState"]
