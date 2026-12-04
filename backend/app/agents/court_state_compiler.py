"""按席位编译事实（施工文档 §6.1 / §6.2）。

本模块只做两件事：

1. :func:`compile_state_facts` 把 ``WorldState`` 压成一层**纯事实**快照
   :class:`StateFacts`：只搬运、只归一、不发明公式。
2. :func:`compile_court_view` 按席位把事实**删减**为该席看得见的那一份。

关键设计（D-24）：白名单不用 ``dict`` 过滤，而用**五个不同的冻结类型**。
这样「财政能不能看到战线部署」是一个**类型问题**，而不是一个运行时
字符串判断问题；写错了在测试里直接是 ``AttributeError``，而不是惄惄泄露。

本模块**不**拼提示词文本。仪表盘渲染属 Commit 4（``prompt_builder``），
事实层与渲染层分开才能在测试里断言「财政拿不到这个字段」。

跨模块边界：只从 :mod:`app.agents.state_compiler` 的**公开**入口取事实
（§6.1 助手，见 D-27），不伸手进它的私有实现，也不引入 ``app.engine.*``。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional

from app.agents.bands import magnitude_band, negotiation_band, normalized_band
from app.agents.lexicon import (
    era_key,
    facility_key,
    policy_key,
    policy_option_key,
    tech_key,
    term_for,
)
from app.agents.memo_parser import MEMO_CONTRACT_VERSION
from app.agents.memo_validator import MemoContext
from app.agents.state_compiler import (
    LegalActionSet,
    border_regions,
    build_legal_actions,
    build_mini_map,
    dashboard_flags,
    diplomatic_targets,
    fortifiable_regions,
    gov_status_text,
    negotiation_pressure,
    own_fronts,
    relation_label,
    treaty_digest,
    war_score_band,
)
from app.domain.court import (
    CourtSeat,
    CourtState,
    SeatMemoryEntry,
    SeatPersona,
    TrustReadback,
)
from app.domain.court_memos import AdvisoryLimits
from app.domain.civ import (
    collect_projected_food_need,
    collect_score_facts,
    country_yield_summary,
)
from app.domain.court_ruleset import (
    civ_enabled as ruleset_civ_enabled,
    court_ruleset as ruleset_for_world,
    max_proposed_works_per_turn as ruleset_max_proposed_works_per_turn,
)
from app.domain.enums import FacilityKind, ProposalStatus, RegionControlStatus, WarStatus, WorksStatus
from app.domain.legacy_policy import policy_rules, policy_state
from app.domain.tech import (
    researchable_ids as tech_researchable_ids,
    tech_rules,
    tech_state,
)
from app.domain.relations_ledger import (
    LedgerEntry, LedgerKind, active_entries as active_ledger_entries,
    ledger_rules as relation_ledger_rules,
)
from app.domain.visibility import visible_to
from app.domain.modifiers import is_facility_unlocked
from app.domain.world import WorldState

# 施工文档 §6.1：本席私有记忆按「未决预测优先、最近优先、已过期丢弃」裁剪。
# 文档未给具体阈值；下列三个上限为自行决断（D-26），依据是 §16.2 的提示词预算：
# 大臣提示词比领袖提示词短，记忆段不应压过仪表盘。
SEAT_MEMORY_MAX_ENTRIES: int = 6
SEAT_MEMORY_MAX_CHARS: int = 600
SEAT_MEMORY_HORIZON_TURNS: int = 10

# 本模块产出的视图包会告诉模型它要按哪一版奏报契约输出。
OUTPUT_CONTRACT_VERSION: int = MEMO_CONTRACT_VERSION


def _enum_text(value: object) -> str:
    """把枚举或任意值转为稳定的字符串表示。

    Args:
        value: 枚举成员或普通值。

    Returns:
        枚举的 ``value``；否则 ``str(value)``；``None`` 返回空串。
    """
    if value is None:
        return ""
    inner = getattr(value, "value", None)
    if isinstance(inner, str):
        return inner
    return str(value)


# ---------------------------------------------------------------- 事实层
@dataclass(frozen=True)
class LedgerFacts:
    """账面事实（财政与君主可见）。

    Attributes:
        treasury: 国库存量。
        income_per_turn: 本回合已结算净收支（税收 + 贸易 − 军费维持 − 前线补给）。
        food_stock: 粮仓存量。
        industry: 工业值。
    """

    treasury: int
    income_per_turn: int
    food_stock: int
    industry: float


@dataclass(frozen=True)
class ManpowerFacts:
    """人力事实。

    Attributes:
        available: 预备人力。
        mobilized: 已动员人力。
    """

    available: int
    mobilized: int


@dataclass(frozen=True)
class HomeFacts:
    """国内事实（内政与君主可见）。

    Attributes:
        stability: 稳定度原值。
        stability_band: 稳定度模糊档。
        war_exhaustion: 厌战原值。
        war_exhaustion_band: 厌战模糊档。
        government_status: 政府状态枚举值。
        government_status_text: 政府状态中文。
        population_total: 控制区人口总和。
        occupied_regions: 本国实控但不拥有的地区 ID。
        resisting_regions: 上述地区中仍处于争夺状态的部分。
        flags: 仪表盘告警标语。
    """

    stability: float
    stability_band: str
    war_exhaustion: float
    war_exhaustion_band: str
    government_status: str
    government_status_text: str
    population_total: int
    occupied_regions: tuple[str, ...]
    resisting_regions: tuple[str, ...]
    flags: tuple[str, ...]


@dataclass(frozen=True)
class MilitaryFacts:
    """军事事实（军务与君主可见）。

    Attributes:
        quality: 军队质量。
        logistics_capacity: 后勤能力。
        readiness: 备战度。
        morale: 士气。
        fortifiable_regions: 还能继续修建工事的地区 ID。
        border_regions: 边境地区 ID。
    """

    quality: float
    logistics_capacity: float
    readiness: float
    morale: float
    fortifiable_regions: tuple[str, ...]
    border_regions: tuple[str, ...]


@dataclass(frozen=True)
class FrontFact:
    """一条战线上与本国相关的事实。

    Attributes:
        front_id: 战线 ID。
        war_id: 所属战争 ID。
        deployed: 本国在该线部署。
        supply: 本国在该线补给。
        entrenchment: 本国在该线工事度。
        readiness: 本国在该线备战度。
        morale: 本国在该线士气。
        last_battle_result: 上一次交战结果文本。
    """

    front_id: str
    war_id: str
    deployed: int
    supply: float
    entrenchment: float
    readiness: float
    morale: float
    last_battle_result: str


@dataclass(frozen=True)
class WarFact:
    """一场战争与本国相关的事实。

    Attributes:
        war_id: 战争 ID。
        opponent_ids: 对手国 ID。
        goal_digest: 战争目标摘要。
        war_score: 本国战局分数。
        war_score_band: 优势 / 均势 / 劣势。
        front_trend: 推进 / 胶着 / 后退，由战局档位映射（D-28）。
        negotiation_pressure: 谈判压力原值。
        negotiation_pressure_band: 谈判压力模糊档。
        own_casualties: 本国累计伤亡。
        fronts: 本国参与的战线事实。
    """

    war_id: str
    opponent_ids: tuple[str, ...]
    goal_digest: str
    war_score: float
    war_score_band: str
    front_trend: str
    negotiation_pressure: float
    negotiation_pressure_band: str
    own_casualties: int
    fronts: tuple[FrontFact, ...]


@dataclass(frozen=True)
class RelationFact:
    """与另一国的关系事实。

    Attributes:
        country_id: 对方国 ID。
        country_name: 对方国名。
        relation: 关系标签。
        treaty_digest: 条约摘要。
        reputation_band: 对方声誉模糊档。
    """

    country_id: str
    country_name: str
    relation: str
    treaty_digest: str
    reputation_band: str


@dataclass(frozen=True)
class ProposalFact:
    """一条待响应的入站提议。

    Attributes:
        proposal_id: 提议 ID。
        proposal_type: 提议类型。
        sender: 发起国 ID。
        is_secret: 是否密使。
        content: 提议正文。
        expires_turn: 失效回合；未设时为 ``None``。
    """

    proposal_id: str
    proposal_type: str
    sender: str
    is_secret: bool
    content: str
    expires_turn: Optional[int]


@dataclass(frozen=True)
class StateFacts:
    """一国一回合的全量事实快照（施工文档 §6.1）。

    只有君主看得到它的全部；四臣各自只看到其中一部分（见五个白名单类型）。

    Attributes:
        simulation_id: 模拟 ID。
        turn: 当前回合。
        max_turns: 总回合数。
        country_id: 国家 ID。
        country_name: 国家名。
        ledger: 账面事实。
        manpower: 人力事实。
        home: 国内事实。
        military: 军事事实。
        wars: 战争事实。
        relations: 关系事实。
        pending_proposals: 待响应提议。
        diplomatic_targets: 可作为外交对象的国家 ID。
        legal_actions: 本回合合法动作集。
        commitment_ranges: 动作名 → commitment 合法区间。
    """

    simulation_id: str
    turn: int
    max_turns: int
    country_id: str
    country_name: str
    ledger: LedgerFacts
    manpower: ManpowerFacts
    home: HomeFacts
    military: MilitaryFacts
    wars: tuple[WarFact, ...]
    relations: tuple[RelationFact, ...]
    pending_proposals: tuple[ProposalFact, ...]
    diplomatic_targets: tuple[str, ...]
    legal_actions: LegalActionSet
    commitment_ranges: dict[str, tuple[float, float]]


def compile_state_facts(
    *, country_id: str, world: WorldState, turn: Optional[int] = None
) -> StateFacts:
    """把世界状态压成一国的纯事实快照（施工文档 §6.1）。

    只搬运、只归一、不发明公式。所有衍生量（战局档、谈判压力、告警标语）
    一律调用 :mod:`app.agents.state_compiler` 的 §6.1 公开助手，与领袖链路
    共用同一套事实来源，避免两套数字对不上。

    Args:
        country_id: 国家 ID。
        world: 世界状态。
        turn: 回合号；缺省取 ``world.simulation.current_turn``。

    Returns:
        :class:`StateFacts`。

    Raises:
        ValueError: ``country_id`` 不在世界中。
    """
    c = world.countries.get(country_id)
    if c is None:
        raise ValueError(f"\u672a\u77e5\u56fd\u5bb6 ID: {country_id}")

    pkg_turn = int(turn if turn is not None else world.simulation.current_turn)

    occupied: list[str] = []
    resisting: list[str] = []
    population_total = 0
    for r in sorted(world.regions.values(), key=lambda x: x.id):
        if r.controller_country_id != country_id:
            continue
        population_total += int(r.population or 0)
        if r.owner_country_id != country_id:
            occupied.append(r.id)
            if r.control_status == RegionControlStatus.CONTESTED:
                resisting.append(r.id)

    wars: list[WarFact] = []
    for w in sorted(world.wars.values(), key=lambda x: x.id):
        if w.status != WarStatus.ACTIVE:
            continue
        if country_id not in w.attackers and country_id not in w.defenders:
            continue
        opponents = tuple(
            w.defenders if country_id in w.attackers else w.attackers
        )
        score = float(w.war_score_by_country.get(country_id, 0.5))
        band = war_score_band(score)
        pressure = negotiation_pressure(c, score)
        fronts: list[FrontFact] = []
        for f in sorted(world.fronts.values(), key=lambda x: x.id):
            if f.war_id != w.id:
                continue
            if (
                country_id not in f.side_a_countries
                and country_id not in f.side_b_countries
            ):
                continue
            fronts.append(
                FrontFact(
                    front_id=f.id,
                    war_id=f.war_id,
                    deployed=int(f.deployment_by_country.get(country_id, 0) or 0),
                    supply=float(f.supply_by_country.get(country_id, 0.0) or 0.0),
                    entrenchment=float(
                        f.entrenchment_by_country.get(country_id, 0.0) or 0.0
                    ),
                    readiness=float(
                        f.readiness_by_country.get(country_id, 0.0) or 0.0
                    ),
                    morale=float(f.morale_by_country.get(country_id, 0.0) or 0.0),
                    last_battle_result=_enum_text(f.last_battle_result),
                )
            )
        wars.append(
            WarFact(
                war_id=w.id,
                opponent_ids=opponents,
                goal_digest=", ".join(g.type.value for g in w.war_goals)
                or "\u672a\u58f0\u660e",
                war_score=score,
                war_score_band=band,
                front_trend=_FRONT_TREND_BY_BAND.get(band, "\u80f6\u7740"),
                negotiation_pressure=pressure,
                negotiation_pressure_band=negotiation_band(pressure),
                own_casualties=int(w.total_casualties_by_country.get(country_id, 0) or 0),
                fronts=tuple(fronts),
            )
        )

    relations: list[RelationFact] = []
    for other in sorted(world.countries.values(), key=lambda x: x.id):
        if other.id == country_id or not world.is_country_active(other.id):
            continue
        relations.append(
            RelationFact(
                country_id=other.id,
                country_name=other.name,
                relation=relation_label(country_id, other.id, world),
                treaty_digest=treaty_digest(country_id, other.id, world),
                reputation_band=normalized_band(other.diplomatic_reputation),
            )
        )

    proposals: list[ProposalFact] = []
    for p in sorted(world.proposals.values(), key=lambda x: x.id):
        if p.status != ProposalStatus.PENDING:
            continue
        if country_id not in p.recipients:
            continue
        proposals.append(
            ProposalFact(
                proposal_id=p.id,
                proposal_type=_enum_text(p.type),
                sender=p.sender,
                is_secret=bool(p.is_secret),
                content=p.content or "",
                expires_turn=p.expires_turn,
            )
        )

    civ_yields = (
        country_yield_summary(world, country_id)
        if ruleset_civ_enabled(world)
        else {}
    )
    industry = float(civ_yields.get("industry", c.industry or 0.0) or 0.0)

    return StateFacts(
        simulation_id=world.simulation.id,
        turn=pkg_turn,
        max_turns=int(world.simulation.max_turns),
        country_id=country_id,
        country_name=c.name,
        ledger=LedgerFacts(
            treasury=int(c.treasury or 0),
            income_per_turn=int(c.income_per_turn or 0),
            food_stock=int(c.food_stock or 0),
            industry=industry,
        ),
        manpower=ManpowerFacts(
            available=int(c.manpower_available or 0),
            mobilized=int(c.manpower_mobilized or 0),
        ),
        home=HomeFacts(
            stability=float(c.stability),
            stability_band=normalized_band(c.stability),
            war_exhaustion=float(c.war_exhaustion),
            war_exhaustion_band=normalized_band(c.war_exhaustion),
            government_status=_enum_text(c.government_status),
            government_status_text=gov_status_text(c.government_status),
            population_total=population_total,
            occupied_regions=tuple(occupied),
            resisting_regions=tuple(resisting),
            flags=tuple(dashboard_flags(c)),
        ),
        military=MilitaryFacts(
            quality=float(c.military_quality or 0.0),
            logistics_capacity=float(c.logistics_capacity or 0.0),
            readiness=float(c.readiness or 0.0),
            morale=float(c.morale or 0.0),
            fortifiable_regions=tuple(fortifiable_regions(country_id, world)),
            border_regions=tuple(border_regions(country_id, world)),
        ),
        wars=tuple(wars),
        relations=tuple(relations),
        pending_proposals=tuple(proposals),
        diplomatic_targets=tuple(diplomatic_targets(country_id, world)),
        legal_actions=build_legal_actions(country_id, world),
        commitment_ranges={
            "PROBE": (0.10, 0.25),
            "ASSAULT": (0.20, 0.60),
            "BREAKTHROUGH": (0.50, 0.80),
            "MOBILIZE": (
                world.military_constants.mobilize_ratio_min,
                world.military_constants.mobilize_ratio_max,
            ),
        },
    )


# 外务只看得到战线「趋势」，看不到部署数字。趋势直接由战局档位映射，
# 不另立公式，避免两套口径（D-28）。
_FRONT_TREND_BY_BAND: dict[str, str] = {
    "\u4f18\u52bf": "\u63a8\u8fdb",
    "\u5747\u52bf": "\u80f6\u7740",
    "\u52a3\u52bf": "\u540e\u9000",
}

# 提示词文档附录 D 固定三个派系；内政的 FACTION_MOOD 只能在这三个里选。
FIXED_FACTION_NAMES: tuple[str, ...] = (
    "MILITARY_CLIQUE",
    "MERCHANTS",
    "LANDED_NOBLES",
)


# ---------------------------------------------------------------- 五个白名单类型
@dataclass(frozen=True)
class TechProgressFact:
    """一门科技在本国的进展（机制 11）。

    ``tech_name`` 已经过术语词典；``tech_id`` 同时保留，因为内政奏报里的
    ``RESEARCH_FOCUS`` 填的是 ID 而不是译名。``cost_points is None`` 表示规则包
    还没填价（D-170），呈现层据此不得编一个百分比出来。
    """

    tech_id: str
    tech_name: str
    is_military: bool = False
    completed: bool = False
    is_focus: bool = False
    progress_points: float = 0.0
    cost_points: Optional[float] = None


@dataclass(frozen=True)
class ModifierEffectFact:
    """规则包中一条可公开的修正效果；数值原样搬运，不在事实层解释公式。"""

    kind: str
    add: float = 0.0
    mul: float = 1.0


@dataclass(frozen=True)
class BuildableFacilityFact:
    facility_id: str
    facility_name: str
    gold_cost: int
    industry_cost: int
    build_years: float
    facility_description: str = ""
    effects: tuple[ModifierEffectFact, ...] = ()


@dataclass(frozen=True)
class ResearchableTechFact:
    """当前可研科技的决策卡事实；ID 仍是奏报与校验器的机器真源。"""

    tech_id: str
    tech_name: str
    cost_points: float
    prerequisite_labels: tuple[str, ...] = ()
    unlock_labels: tuple[str, ...] = ()
    effects: tuple[ModifierEffectFact, ...] = ()


@dataclass(frozen=True)
class CivGrantRuleFact:
    """君主可见的文明层拨款规则；倍率来自当前规则包，国库来自本回合事实快照。"""

    treasury_gold: float
    adopted_factor: float
    partial_factor: float


@dataclass(frozen=True)
class WorksQueueFact:
    facility_id: str
    facility_name: str
    cell_key: str
    status: str
    industry_invested: float
    industry_required: float
    started_turn: int


@dataclass(frozen=True)
class TradeRouteFact:
    route_id: str
    partner_id: str
    status: str
    base_value: float
    path_length: int
    blocked_by: tuple[str, ...]


@dataclass(frozen=True)
class CivTechFacts:
    """一席看得见的科技与时代事实（冻结契约 §4.5 已切分完）。

    切分在**本模块**完成：每一项都先问过 ``visible_to()``，不可见的字段落缺省值
    （空串 / 0 / 空元组）而不是交给渲染层再判一次。渲染层拿到的就是已经删完的
    那一份，因此「财政能不能看到研究进度」是一个类型/数据问题，不是排版问题。

    ``era_is_max`` 是本国已到规则包最高时代（下一级不存在）；它**不**泄露别国时代。
    """

    era_id: str = ""
    era_name: str = ""
    era_entered_turn: int = 0
    era_is_max: bool = False
    focus_tech_id: str = ""
    focus_tech_name: str = ""
    completed_count: int = 0
    carried_points: float = 0.0
    entries: tuple[TechProgressFact, ...] = ()
    reign_goal_id: str = ""
    reign_goal_title: str = ""
    # 已按席位裁剪并完成术语替换的 ``轴：选项`` 行。君主四条，大臣仅本席一条。
    policy_options: tuple[str, ...] = ()


@dataclass(frozen=True)
class LedgerEntryFact:
    entry_id: str
    kind: str
    cause: str
    counterparty_id: str
    from_country_id: str
    to_country_id: str
    opened_turn: int
    due_turn: int | None
    settled_turn: int | None
    weight: float
    summary: str


@dataclass(frozen=True)
class LedgerCountrySummary:
    country_id: str
    open_promises: int
    grudges: int
    gratitudes: int


@dataclass(frozen=True)
class WarScoreFact:
    country_id: str
    territory: float
    total: float
    rank: int


@dataclass(frozen=True)
class FinanceScoreFact:
    country_id: str
    territory: float
    development: float
    economy: float
    total: float
    rank: int


@dataclass(frozen=True)
class ForeignScoreFact:
    country_id: str
    total: float
    rank: int


@dataclass(frozen=True)
class InteriorScoreFact:
    country_id: str
    territory: float
    development: float
    total: float
    rank: int


@dataclass(frozen=True)
class FinanceVisibleFacts:
    """财政看得见的事实（施工文档 §6.2）。

    故意**没有**战线部署、具体地区、外交提议正文与合法军事动作：
    财政的职责是划钱，不是指挥作战。
    """

    country_name: str
    turn: int
    max_turns: int
    ledger: LedgerFacts
    manpower: ManpowerFacts
    stability_band: str
    war_exhaustion_band: str
    government_status_text: str
    active_war_count: int
    pending_proposal_count: int
    flags: tuple[str, ...]
    trade_routes: tuple[TradeRouteFact, ...] = ()
    # 文明层：时代与科技（机制 11）。``None`` = 本局未开文明层或本席无可见项，
    # 此时仪表盘与旧局逐字节一致。
    civ_tech: Optional[CivTechFacts] = None
    score_facts: tuple[FinanceScoreFact, ...] = ()
    projected_food_need: float | None = None


@dataclass(frozen=True)
class InteriorVisibleFacts:
    """内政看得见的事实（施工文档 §6.2）。

    故意**没有**国库余额与战线部署；保留粮仓是因为民食与稳定直接相关。
    不提供「民食需求量」：施工文档未给公式，发明一个就是造假（痕迹提醒）。
    """

    country_name: str
    turn: int
    max_turns: int
    manpower: ManpowerFacts
    home: HomeFacts
    food_stock: int
    faction_names: tuple[str, ...]
    active_war_count: int
    # 机制 16 的态度真值尚无事实来源。这个可用性位避免名单被误当成立场证据。
    faction_mood_facts_available: bool = False
    # ---- 文明层（冻结契约 §4.3 / §5.1）。四项均带缺省：``ruleset_id`` 为空时
    # 内政仪表盘与旧局逐字节一致。可营造格键是**事实**而不是建议：
    # 它只说「这些格还有空位」，不说应该建什么，也不保证 A 侧一定接单。
    civ_enabled: bool = False
    buildable_cell_keys: tuple[str, ...] = ()
    buildable_facilities: tuple[BuildableFacilityFact, ...] = ()
    works_queue: tuple[WorksQueueFact, ...] = ()
    max_proposed_works_per_turn: int = 0
    researchable_tech_ids: tuple[str, ...] = ()
    researchable_techs: tuple[ResearchableTechFact, ...] = ()
    research_gold_per_point: Optional[float] = None
    # 文明层：时代与科技（机制 11）。``None`` = 本局未开文明层或本席无可见项，
    # 此时仪表盘与旧局逐字节一致。
    civ_tech: Optional[CivTechFacts] = None
    has_unfulfilled_promise: bool | None = None
    score_facts: tuple[InteriorScoreFact, ...] = ()
    projected_food_need: float | None = None


@dataclass(frozen=True)
class WarVisibleFacts:
    """军务看得见的事实（施工文档 §6.2）。

    故意**没有**国库明细与外交提议正文；``advisory_limits`` 是第一波抓下来的
    硬上限，它才是军务应该看的「钱」。
    """

    country_name: str
    turn: int
    max_turns: int
    military: MilitaryFacts
    manpower: ManpowerFacts
    wars: tuple[WarFact, ...]
    commitment_ranges: dict[str, tuple[float, float]]
    advisory_limits: AdvisoryLimits
    # 文明层：时代与科技（机制 11）。``None`` = 本局未开文明层或本席无可见项，
    # 此时仪表盘与旧局逐字节一致。
    civ_tech: Optional[CivTechFacts] = None
    has_old_grudge: bool | None = None
    score_facts: tuple[WarScoreFact, ...] = ()


@dataclass(frozen=True)
class WarDigest:
    """给外务看的战争摘要：只有档位与趋势，没有部署数字。"""

    war_id: str
    opponent_ids: tuple[str, ...]
    goal_digest: str
    war_score_band: str
    front_trend: str
    negotiation_pressure_band: str


@dataclass(frozen=True)
class ForeignVisibleFacts:
    """外务看得见的事实（施工文档 §6.2）。

    故意**没有**战线部署、可用人力与国库明细；战局只以档位与趋势呈现。
    """

    country_name: str
    turn: int
    max_turns: int
    relations: tuple[RelationFact, ...]
    pending_proposals: tuple[ProposalFact, ...]
    diplomatic_targets: tuple[str, ...]
    war_digests: tuple[WarDigest, ...]
    own_reputation_band: str
    advisory_limits: AdvisoryLimits
    trade_routes: tuple[TradeRouteFact, ...] = ()
    # 文明层：时代与科技（机制 11）。``None`` = 本局未开文明层或本席无可见项，
    # 此时仪表盘与旧局逐字节一致。
    civ_tech: Optional[CivTechFacts] = None
    ledger_entries: tuple[LedgerEntryFact, ...] = ()
    ledger_remaining_count: int = 0
    score_facts: tuple[ForeignScoreFact, ...] = ()


@dataclass(frozen=True)
class MonarchVisibleFacts:
    """君主看得见全部事实，加上第一波得出的硬上限。"""

    facts: StateFacts
    advisory_limits: AdvisoryLimits
    # 文明层：时代与科技（机制 11）。``None`` = 本局未开文明层或本席无可见项，
    # 此时仪表盘与旧局逐字节一致。
    civ_tech: Optional[CivTechFacts] = None
    civ_grant_rules: Optional[CivGrantRuleFact] = None
    ledger_summaries: tuple[LedgerCountrySummary, ...] = ()
    score_facts: tuple[FinanceScoreFact, ...] = ()
    projected_food_need: float | None = None


CourtVisibleFacts = (
    FinanceVisibleFacts
    | InteriorVisibleFacts
    | WarVisibleFacts
    | ForeignVisibleFacts
    | MonarchVisibleFacts
)


@dataclass(frozen=True)
class CourtViewPackage:
    """一席一回合的输入包（施工文档 §6.2）。

    Attributes:
        simulation_id: 模拟 ID。
        turn: 回合。
        country_id: 国家 ID。
        seat: 席位。
        persona: 在任者人格；无朝廷状态时为 ``None``。
        trust_band: 信任模糊档；未知时为空串（不伪造 0.5）。
        last_readback: 上一次信任回读。
        private_memories: 已裁剪的本席私有记忆。
        visible_facts: 五个白名单类型之一。
        legal_actions: 本席可用的合法动作；财政/内政为 ``None``（D-25）。
        global_map: 全朝公开的六边形格位与实际控制权图；不含席位私密真值或战线接触面。
        known_country_ids: 本席可见的国家 ID。
        output_contract_version: 奏报契约版本。
        civ_enabled: 文明层开关（冻结契约 §4.3）。源头只有一个：
            :func:`app.domain.court_ruleset.civ_enabled`。渲染层不得自行读
            ``world.ruleset_id`` 再判一次，否则同一回合会出现两个不同的真相。
    """

    simulation_id: str
    turn: int
    country_id: str
    seat: CourtSeat
    persona: Optional[SeatPersona]
    trust_band: str
    last_readback: Optional[TrustReadback]
    private_memories: tuple[SeatMemoryEntry, ...]
    visible_facts: CourtVisibleFacts
    legal_actions: Optional[LegalActionSet]
    # 公共地图叠层不属于四种职责事实白名单；它只展示格位与控制权，
    # 因此不会把敌军部署、国库、人口或席位私有记忆跨席位泄露。
    global_map: Optional[str]
    known_country_ids: tuple[str, ...]
    output_contract_version: int
    civ_enabled: bool = False


def prune_seat_memories(
    entries: list[SeatMemoryEntry],
    *,
    current_turn: int,
    pending_prediction_ids: frozenset[str] = frozenset(),
    max_entries: int = SEAT_MEMORY_MAX_ENTRIES,
    max_chars: int = SEAT_MEMORY_MAX_CHARS,
    horizon_turns: int = SEAT_MEMORY_HORIZON_TURNS,
) -> tuple[SeatMemoryEntry, ...]:
    """按「未决预测优先、最近优先、已过期丢弃」裁剪本席记忆（§6.1）。

    Args:
        entries: 原始记忆列表（不被修改）。
        current_turn: 当前回合。
        pending_prediction_ids: 尚未判定的预测 ID 集合。
        max_entries: 最多保留条数。
        max_chars: 正文累计字符上限。
        horizon_turns: 回望窗口；更早的记忆丢弃，除非挂着未决预测。

    Returns:
        裁剪后的记忆元组，按「未决优先、回合降序」排列。

    Raises:
        ValueError: ``max_entries`` 或 ``max_chars`` 为负。
    """
    if max_entries < 0 or max_chars < 0:
        raise ValueError("max_entries / max_chars \u4e0d\u5f97\u4e3a\u8d1f")
    floor_turn = current_turn - horizon_turns
    kept: list[SeatMemoryEntry] = []
    for e in entries:
        pending = bool(
            e.related_prediction_id and e.related_prediction_id in pending_prediction_ids
        )
        if not pending and e.turn < floor_turn:
            continue
        kept.append(e)
    kept.sort(
        key=lambda e: (
            0
            if (
                e.related_prediction_id
                and e.related_prediction_id in pending_prediction_ids
            )
            else 1,
            -e.turn,
        )
    )
    out: list[SeatMemoryEntry] = []
    used = 0
    for e in kept:
        if len(out) >= max_entries:
            break
        cost = len(e.text)
        if out and used + cost > max_chars:
            break
        out.append(e)
        used += cost
    return tuple(out)


def _buildable_cell_keys(world: WorldState, country_id: str) -> tuple[str, ...]:
    """本国控制格里**还有空营造位**的格键，字典序。

    控制权真源是 ``HexCell.controller_country_id``（走 ``world.controlled_hexes``），
    与 ``domain/civ.py`` 的口径一致：被占格的产出归实际控制者，营造位也归它。

    为何只过滤「有空位」而不做更多校验（冻结契约 §八.2 不变式 4：线不是墙）：
    本函数只负责把仪表盘列得准，真正的可建判定（所有权、门槛、重复下单）
    在 A 侧 ``plan_works``，它会回 ``BLOCKED``。B 侧多刚一层只会多一份会漂的真相。

    Args:
        world: 世界状态。
        country_id: 本国 ID。

    Returns:
        格键元组；``cell_state`` 未初始化时为空元组。
    """
    states = getattr(world, "cell_state", None) or {}
    pending_by_cell: dict[str, int] = {}
    for order in (getattr(world, "works_queue", None) or {}).get(country_id, ()):
        status = getattr(getattr(order, "status", None), "value", getattr(order, "status", ""))
        if status in {WorksStatus.QUEUED.value, WorksStatus.IN_PROGRESS.value}:
            pending_by_cell[order.cell_key] = pending_by_cell.get(order.cell_key, 0) + 1
    keys: list[str] = []
    for cell in world.controlled_hexes(country_id):
        state = states.get(cell.key)
        if state is None:
            continue
        occupied = len(state.facilities) + pending_by_cell.get(state.cell_key, 0)
        if occupied < int(state.facility_slots):
            keys.append(state.cell_key)
    return tuple(sorted(keys))


def _effect_fact(kind: object, *, add: float = 0.0, mul: float = 1.0) -> ModifierEffectFact:
    """把两种规则规格统一成只读效果事实，不计算叠加后的最终产出。"""
    return ModifierEffectFact(kind=_enum_text(kind), add=float(add), mul=float(mul))


def _buildable_facilities(world: WorldState, country_id: str) -> tuple[BuildableFacilityFact, ...]:
    ruleset = ruleset_for_world(world)
    if ruleset is None:
        return ()
    lexicon = getattr(ruleset, "lexicon", None)
    out: list[BuildableFacilityFact] = []
    for facility in sorted(FacilityKind, key=lambda item: item.value):
        spec = ruleset.facilities.get(facility)
        if (spec is None or spec.gold_cost is None or spec.industry_cost is None
                or spec.build_years is None
                or not is_facility_unlocked(world, country_id, facility)):
            continue
        effects: list[ModifierEffectFact] = []
        for kind, values in sorted(
            spec.modifiers.items(), key=lambda pair: _enum_text(pair[0])
        ):
            add = values.get("add", 0.0)
            mul = values.get("mul", 1.0)
            effects.append(_effect_fact(
                kind,
                add=0.0 if add is None else float(add),
                mul=1.0 if mul is None else float(mul),
            ))
        out.append(BuildableFacilityFact(
            facility_id=facility.value,
            facility_name=term_for(facility_key(facility), lexicon=lexicon),
            gold_cost=int(spec.gold_cost),
            industry_cost=int(spec.industry_cost),
            build_years=float(spec.build_years),
            facility_description=term_for(
                facility_key(facility, "desc"), lexicon=lexicon
            ),
            effects=tuple(effects),
        ))
    return tuple(out)


def _works_queue_facts(world: WorldState, country_id: str) -> tuple[WorksQueueFact, ...]:
    ruleset = ruleset_for_world(world)
    lexicon = getattr(ruleset, "lexicon", None) if ruleset is not None else None
    out: list[WorksQueueFact] = []
    for order in (getattr(world, "works_queue", None) or {}).get(country_id, ()):
        status = getattr(getattr(order, "status", None), "value", getattr(order, "status", ""))
        if status not in {WorksStatus.QUEUED.value, WorksStatus.IN_PROGRESS.value}:
            continue
        facility = order.facility
        out.append(WorksQueueFact(
            facility_id=facility.value,
            facility_name=term_for(facility_key(facility), lexicon=lexicon),
            cell_key=order.cell_key,
            status=status,
            industry_invested=float(order.industry_invested),
            industry_required=float(order.industry_required),
            started_turn=int(order.started_turn),
        ))
    return tuple(sorted(out, key=lambda item: (item.started_turn, item.cell_key, item.facility_id)))


def _trade_route_facts(world: WorldState, country_id: str) -> tuple[TradeRouteFact, ...]:
    out: list[TradeRouteFact] = []
    for route in getattr(world, "trade_routes", None) or ():
        members = tuple(part for part in route.pair_key.split("|") if part)
        if country_id not in members or len(members) != 2:
            continue
        partner_id = members[1] if members[0] == country_id else members[0]
        out.append(TradeRouteFact(
            route_id=route.route_id,
            partner_id=partner_id,
            status=getattr(route.status, "value", str(route.status)),
            base_value=float(route.base_value),
            path_length=len(route.path_cell_keys),
            blocked_by=tuple(sorted(route.blocked_by)),
        ))
    return tuple(sorted(out, key=lambda item: item.route_id))


def _named_tech_label(tech_id: str, *, lexicon: object) -> str:
    return f"{term_for(tech_key(tech_id), lexicon=lexicon)}（{tech_id}）"


def _unlock_label(unlock_id: str, *, lexicon: object) -> str:
    """已知设施解锁显示名称与 ID；未来其他解锁类型保留原 ID。"""
    try:
        facility = FacilityKind(unlock_id)
    except ValueError:
        return unlock_id
    return f"{term_for(facility_key(facility), lexicon=lexicon)}（{unlock_id}）"


def _researchable_tech_facts(
    world: WorldState, country_id: str
) -> tuple[ResearchableTechFact, ...]:
    """本国当前可研科技卡；只公开已满足门槛的候选及其规则包明文。"""
    rules = tech_rules(world)
    if rules is None:
        return ()
    state = tech_state(world, country_id)
    if state is None:
        return ()
    lexicon = getattr(ruleset_for_world(world), "lexicon", None)
    out: list[ResearchableTechFact] = []
    for tech_id in tech_researchable_ids(rules, state):
        spec = rules.tech(tech_id)
        if spec is None or spec.cost is None:
            continue
        effects = tuple(
            _effect_fact(item.kind, add=item.add, mul=item.mul)
            for item in sorted(spec.modifiers, key=lambda item: _enum_text(item.kind))
        )
        out.append(ResearchableTechFact(
            tech_id=tech_id,
            tech_name=term_for(tech_key(tech_id), lexicon=lexicon),
            cost_points=float(spec.cost),
            prerequisite_labels=tuple(
                _named_tech_label(item, lexicon=lexicon) for item in spec.prereqs
            ),
            unlock_labels=tuple(
                _unlock_label(item, lexicon=lexicon) for item in spec.unlocks
            ),
            effects=effects,
        ))
    return tuple(out)


def _civ_tech_facts(
    world: WorldState, country_id: str, seat: CourtSeat
) -> Optional[CivTechFacts]:
    """本席看得见的时代与科技事实（机制 11）。

    次序铁律（施工文档 B §9.2）：**先问登记表，再塞事实包**。每一项都过
    ``visible_to()``，而不是在渲染层重写一遍席位判断——否则同一回合会出现
    两份不同的「谁能看到什么」。

    返回 ``None`` 的三种情形均为**正常**：本局未开文明层、规则包没有 ``tech``
    段、该国还没建科技账（UPKEEP ⑥ 尚未跑过第一回）。此时仪表盘逐字节回到旧局。

    军务那一列只留**带 ``military`` 标记**的项（标记由 ``tech.yaml`` 声明，
    代码不按 ID 猜）；不带标记的科技对军务而言不存在，连计数也不进。
    """
    if not ruleset_civ_enabled(world):
        return None
    rules = tech_rules(world)
    if rules is None:
        return None
    state = tech_state(world, country_id)
    if state is None:
        return None

    lexicon = getattr(ruleset_for_world(world), "lexicon", None)
    military_only = seat is CourtSeat.WAR_MINISTER

    p_rules = policy_rules(world)
    p_state = policy_state(world, country_id)
    goal_id = ""
    goal_title = ""
    policy_options: list[str] = []
    if p_rules is not None and p_state is not None:
        if (
            p_state.reign_goal is not None
            and visible_to("country_policy.reign_goal", seat)
        ):
            goal_id = p_state.reign_goal.goal_id
            goal_spec = p_rules.reign_goal(goal_id)
            goal_title = goal_spec.title if goal_spec is not None else goal_id
        if visible_to("country_policy.active", seat):
            axes = (
                p_rules.axes
                if seat is CourtSeat.MONARCH
                else tuple(
                    axis for axis in p_rules.axes if axis.seat == seat.value
                )
            )
            for axis in axes:
                option_id = p_state.active.get(axis.id, "") or axis.default_option
                policy_options.append(
                    f"{term_for(policy_key(axis.id), lexicon=lexicon)}："
                    f"{term_for(policy_option_key(axis.id, option_id), lexicon=lexicon)}"
                )

    era_id = state.era if visible_to("country_tech.era", seat) else ""
    era_name = term_for(era_key(era_id), lexicon=lexicon) if era_id else ""
    entered = (
        max(0, int(state.era_entered_turn))
        if visible_to("country_tech.era_entered_turn", seat)
        else 0
    )
    # 时代上限只看本规则包里有没有下一级，与别国进度无关。
    era_is_max = bool(era_id) and rules.next_era(era_id) is None

    show_list = visible_to("country_tech.unlocked", seat)
    show_focus = visible_to("country_tech.current_focus", seat)
    show_progress = visible_to("country_tech.progress", seat)
    show_points = visible_to("country_tech.research_points", seat)

    focus_id = (state.current_focus or "") if show_focus else ""
    focus_spec = rules.tech(focus_id) if focus_id else None
    if military_only and focus_spec is not None and not focus_spec.is_military:
        focus_id = ""
        focus_spec = None
    focus_name = term_for(tech_key(focus_id), lexicon=lexicon) if focus_id else ""

    done = set(state.unlocked)
    entries: list[TechProgressFact] = []
    completed_count = 0
    if show_list:
        for spec in rules.techs:
            if military_only and not spec.is_military:
                continue
            is_done = spec.id in done
            if is_done:
                completed_count += 1
            points = (
                float(state.progress.get(spec.id, 0.0) or 0.0) if show_progress else 0.0
            )
            # 只列「已成、在做、投过点」三类；没动过的整棵科技树不是仪表盘的内容。
            if not is_done and points <= 0.0 and spec.id != focus_id:
                continue
            entries.append(TechProgressFact(
                tech_id=spec.id,
                tech_name=term_for(tech_key(spec.id), lexicon=lexicon),
                is_military=spec.is_military,
                completed=is_done,
                is_focus=spec.id == focus_id,
                progress_points=points,
                cost_points=spec.cost,
            ))

    return CivTechFacts(
        era_id=era_id,
        era_name=era_name,
        era_entered_turn=entered,
        era_is_max=era_is_max,
        focus_tech_id=focus_id,
        focus_tech_name=focus_name,
        completed_count=completed_count,
        carried_points=(
            max(0.0, float(state.research_points)) if show_points else 0.0
        ),
        entries=tuple(entries),
        reign_goal_id=goal_id,
        reign_goal_title=goal_title,
        policy_options=tuple(policy_options),
    )


def _ledger_source(world: WorldState, country_id: str, seat: CourtSeat):
    if not ruleset_civ_enabled(world) or not visible_to("relation_ledger.entries", seat):
        return (), None
    rules = relation_ledger_rules(world)
    if rules is None:
        return (), None
    return tuple(e for e in active_ledger_entries(world, country_id, rules)
                 if e.entry_id and e.from_country_id and e.to_country_id), rules


def _ledger_counterparty(entry: LedgerEntry, country_id: str) -> str:
    return entry.to_country_id if entry.from_country_id == country_id else entry.from_country_id


def _ledger_boolean(world, country_id, seat, kind):
    entries, rules = _ledger_source(world, country_id, seat)
    if rules is None:
        return None
    if kind is LedgerKind.PROMISE:
        return any(e.kind is kind and e.settled_turn is None and not e.fulfilled for e in entries)
    return any(e.kind is kind for e in entries)


def _foreign_ledger_facts(world, country_id):
    entries, rules = _ledger_source(world, country_id, CourtSeat.FOREIGN_MINISTER)
    if rules is None or not visible_to("relation_ledger.pair_key", CourtSeat.FOREIGN_MINISTER):
        return (), 0
    limit = getattr(rules, "foreign_entries_max", None)
    if limit is None or int(limit) <= 0:
        return (), 0
    ordered = sorted(entries, key=lambda e: (-float(e.weight), e.entry_id))
    shown = ordered[:int(limit)]
    facts = tuple(LedgerEntryFact(
        entry_id=e.entry_id, kind=e.kind.value, cause=e.cause,
        counterparty_id=_ledger_counterparty(e, country_id),
        from_country_id=e.from_country_id, to_country_id=e.to_country_id,
        opened_turn=int(e.opened_turn), due_turn=e.due_turn, settled_turn=e.settled_turn,
        weight=float(e.weight), summary=e.summary or e.note,
    ) for e in shown)
    return facts, max(0, len(ordered)-len(shown))


def _monarch_ledger_summaries(world, country_id):
    entries, rules = _ledger_source(world, country_id, CourtSeat.MONARCH)
    if rules is None or not visible_to("relation_ledger.pair_key", CourtSeat.MONARCH):
        return ()
    grouped = {}
    for entry in entries:
        other = _ledger_counterparty(entry, country_id)
        counts = grouped.setdefault(other, {kind: 0 for kind in LedgerKind})
        if entry.kind is LedgerKind.PROMISE and (entry.settled_turn is not None or entry.fulfilled):
            continue
        counts[entry.kind] += 1
    return tuple(LedgerCountrySummary(
        country_id=other, open_promises=c[LedgerKind.PROMISE],
        grudges=c[LedgerKind.GRUDGE], gratitudes=c[LedgerKind.GRATITUDE])
        for other,c in sorted(grouped.items()) if sum(c.values()) > 0)


ScoreVisibleFact = WarScoreFact | FinanceScoreFact | ForeignScoreFact | InteriorScoreFact


def _score_facts_for(
    world: WorldState, seat: CourtSeat
) -> tuple[ScoreVisibleFact, ...]:
    """消费 X-A-2，并在类型边界前按 A 的可见性表删字段。"""
    if not ruleset_civ_enabled(world):
        return ()
    rows = sorted(
        collect_score_facts(world),
        key=lambda item: (int(item.rank), item.country_id),
    )
    visible = lambda field: visible_to(f"score_facts.{field}", seat)
    out: list[ScoreVisibleFact] = []
    for item in rows:
        common = {
            "country_id": item.country_id,
            "total": float(item.total),
            "rank": int(item.rank),
        }
        if not all(visible(field) for field in ("country_id", "total", "rank")):
            continue
        if seat is CourtSeat.WAR_MINISTER:
            if visible("territory"):
                out.append(WarScoreFact(
                    **common, territory=float(item.territory)
                ))
        elif seat in (CourtSeat.FINANCE_MINISTER, CourtSeat.MONARCH):
            if all(visible(field) for field in ("territory", "development", "economy")):
                out.append(FinanceScoreFact(
                    **common,
                    territory=float(item.territory),
                    development=float(item.development),
                    economy=float(item.economy),
                ))
        elif seat is CourtSeat.INTERIOR_MINISTER:
            if all(visible(field) for field in ("territory", "development")):
                out.append(InteriorScoreFact(
                    **common,
                    territory=float(item.territory),
                    development=float(item.development),
                ))
        else:
            out.append(ForeignScoreFact(**common))
    return tuple(out)


def _food_need_for(world: WorldState, country_id: str) -> float | None:
    """消费 X-A-3；公式仍由 A 的人口层唯一真源持有。"""
    if not ruleset_civ_enabled(world):
        return None
    return collect_projected_food_need(world, country_id)


def _civ_grant_rule_fact(
    world: WorldState, facts: StateFacts
) -> Optional[CivGrantRuleFact]:
    """把当前规则包的拨款倍率与本国国库快照交给君主；兼容局保持缺省。"""
    if not ruleset_civ_enabled(world):
        return None
    ruleset = ruleset_for_world(world)
    if ruleset is None:
        return None
    return CivGrantRuleFact(
        treasury_gold=max(0.0, float(facts.ledger.treasury)),
        adopted_factor=float(ruleset.works_grant_factor_adopted),
        partial_factor=float(ruleset.works_grant_factor_partial),
    )


def compile_court_view(
    *,
    seat: CourtSeat,
    facts: StateFacts,
    world: WorldState,
    court_state: Optional[CourtState] = None,
    advisory_limits: Optional[AdvisoryLimits] = None,
) -> CourtViewPackage:
    """把全量事实删减为一席看得见的那一份（施工文档 §6.2）。

    Args:
        seat: 席位。
        facts: :func:`compile_state_facts` 的结果。
        world: 世界状态（只用于读本国声誉）。
        court_state: 本国朝廷状态；缺省时人格/信任/记忆为空。
        advisory_limits: 第一波得出的硬上限；军务/外务/君主必须提供。

    Returns:
        :class:`CourtViewPackage`。

    Raises:
        ValueError: 第二波/第三波席位缺 ``advisory_limits``，或 ``facts`` 与
            ``court_state`` 的国家不一致。
    """
    if court_state is not None and court_state.country_id != facts.country_id:
        raise ValueError(
            f"court_state.country_id={court_state.country_id} "
            f"\u4e0e facts.country_id={facts.country_id} \u4e0d\u4e00\u81f4"
        )
    needs_limits = seat in (
        CourtSeat.WAR_MINISTER,
        CourtSeat.FOREIGN_MINISTER,
        CourtSeat.MONARCH,
    )
    if needs_limits and advisory_limits is None:
        raise ValueError(
            f"{seat.value} \u5c5e\u4e8e\u7b2c\u4e8c/\u7b2c\u4e09\u6ce2\uff0c"
            "\u5fc5\u987b\u5148\u6709 advisory_limits"
        )

    persona: Optional[SeatPersona] = None
    trust_band = ""
    last_readback: Optional[TrustReadback] = None
    memories: tuple[SeatMemoryEntry, ...] = ()
    if court_state is not None and seat in court_state.seats:
        seat_state = court_state.seats[seat]
        persona = seat_state.incumbent.persona
        trust_band = normalized_band(max(0.0, min(1.0, float(seat_state.trust))))
        last_readback = seat_state.last_readback
        memories = prune_seat_memories(
            list(seat_state.private_memories),
            current_turn=facts.turn,
            pending_prediction_ids=frozenset(
                p.prediction_id for p in seat_state.pending_predictions
            ),
        )

    active_wars = len(facts.wars)
    # 一席一份，切分已在 ``_civ_tech_facts`` 内部完成。
    civ_tech = _civ_tech_facts(world, facts.country_id, seat)
    score_facts = _score_facts_for(world, seat)
    food_need = (
        _food_need_for(world, facts.country_id)
        if seat in (CourtSeat.FINANCE_MINISTER, CourtSeat.INTERIOR_MINISTER, CourtSeat.MONARCH)
        else None
    )
    legal: Optional[LegalActionSet]
    visible: CourtVisibleFacts
    known_ids: tuple[str, ...]

    if seat is CourtSeat.FINANCE_MINISTER:
        legal = None
        known_ids = ()
        visible = FinanceVisibleFacts(
            country_name=facts.country_name,
            turn=facts.turn,
            max_turns=facts.max_turns,
            ledger=facts.ledger,
            manpower=facts.manpower,
            stability_band=facts.home.stability_band,
            war_exhaustion_band=facts.home.war_exhaustion_band,
            government_status_text=facts.home.government_status_text,
            active_war_count=active_wars,
            pending_proposal_count=len(facts.pending_proposals),
            flags=facts.home.flags,
            trade_routes=_trade_route_facts(world, facts.country_id),
            civ_tech=civ_tech,
            score_facts=score_facts,
            projected_food_need=food_need,
        )
    elif seat is CourtSeat.INTERIOR_MINISTER:
        legal = None
        known_ids = ()
        civ_on = ruleset_civ_enabled(world)
        research_rules = tech_rules(world) if civ_on else None
        researchable_techs = (
            _researchable_tech_facts(world, facts.country_id) if civ_on else ()
        )
        visible = InteriorVisibleFacts(
            country_name=facts.country_name,
            turn=facts.turn,
            max_turns=facts.max_turns,
            manpower=facts.manpower,
            home=facts.home,
            food_stock=facts.ledger.food_stock,
            faction_names=FIXED_FACTION_NAMES,
            active_war_count=active_wars,
            # Step 1 尚未接入机制 16 的派系态度数据；名称仅供协议识别，不能推断立场。
            faction_mood_facts_available=False,
            civ_enabled=civ_on,
            buildable_cell_keys=(
                _buildable_cell_keys(world, facts.country_id) if civ_on else ()
            ),
            buildable_facilities=(
                _buildable_facilities(world, facts.country_id) if civ_on else ()
            ),
            works_queue=(
                _works_queue_facts(world, facts.country_id) if civ_on else ()
            ),
            max_proposed_works_per_turn=(
                ruleset_max_proposed_works_per_turn(world) if civ_on else 0
            ),
            # 可研科技清单（机制 11）。空元组仍是合法状态：规则包未填价（D-170）或
            # 本国尚未建科技账时就是空的，校验器按 D-165 落 NONE 并计
            # ``UNAVAILABLE_FACT``，而不是编一个科技 ID。
            researchable_tech_ids=tuple(
                item.tech_id for item in researchable_techs
            ),
            researchable_techs=researchable_techs,
            research_gold_per_point=(
                float(research_rules.research_gold_per_point)
                if research_rules is not None
                and research_rules.research_gold_per_point is not None
                else None
            ),
            civ_tech=civ_tech,
            has_unfulfilled_promise=_ledger_boolean(world, facts.country_id, seat, LedgerKind.PROMISE),
            score_facts=score_facts,
            projected_food_need=food_need,
        )
    elif seat is CourtSeat.WAR_MINISTER:
        assert advisory_limits is not None
        legal = replace(facts.legal_actions, diplomatic=[])
        known_ids = tuple(
            sorted({cid for w in facts.wars for cid in w.opponent_ids})
        )
        visible = WarVisibleFacts(
            country_name=facts.country_name,
            turn=facts.turn,
            max_turns=facts.max_turns,
            military=facts.military,
            manpower=facts.manpower,
            wars=facts.wars,
            commitment_ranges=dict(facts.commitment_ranges),
            advisory_limits=advisory_limits, civ_tech=civ_tech,
            has_old_grudge=_ledger_boolean(world, facts.country_id, seat, LedgerKind.GRUDGE),
            score_facts=score_facts,
        )
    elif seat is CourtSeat.FOREIGN_MINISTER:
        assert advisory_limits is not None
        legal = replace(
            facts.legal_actions,
            main_military=[],
            attack_target_owners=[],
            blockade_target_notes=[],
            blockade_targets_truncated=0,
        )
        known_ids = tuple(
            sorted(
                {r.country_id for r in facts.relations}
                | set(facts.diplomatic_targets)
            )
        )
        me = world.countries[facts.country_id]
        ledger_entries, ledger_remaining = _foreign_ledger_facts(world, facts.country_id)
        visible = ForeignVisibleFacts(
            country_name=facts.country_name,
            turn=facts.turn,
            max_turns=facts.max_turns,
            relations=facts.relations,
            pending_proposals=facts.pending_proposals,
            diplomatic_targets=facts.diplomatic_targets,
            war_digests=tuple(
                WarDigest(
                    war_id=w.war_id,
                    opponent_ids=w.opponent_ids,
                    goal_digest=w.goal_digest,
                    war_score_band=w.war_score_band,
                    front_trend=w.front_trend,
                    negotiation_pressure_band=w.negotiation_pressure_band,
                )
                for w in facts.wars
            ),
            own_reputation_band=normalized_band(me.diplomatic_reputation),
            advisory_limits=advisory_limits, civ_tech=civ_tech,
            trade_routes=_trade_route_facts(world, facts.country_id),
            ledger_entries=ledger_entries, ledger_remaining_count=ledger_remaining,
            score_facts=score_facts,
        )
    else:
        assert advisory_limits is not None
        legal = facts.legal_actions
        known_ids = tuple(
            sorted(
                {r.country_id for r in facts.relations}
                | set(facts.diplomatic_targets)
                | {cid for w in facts.wars for cid in w.opponent_ids}
            )
        )
        visible = MonarchVisibleFacts(
            facts=facts, advisory_limits=advisory_limits, civ_tech=civ_tech,
            civ_grant_rules=_civ_grant_rule_fact(world, facts),
            ledger_summaries=_monarch_ledger_summaries(world, facts.country_id),
            score_facts=score_facts,
            projected_food_need=food_need,
        )

    return CourtViewPackage(
        simulation_id=facts.simulation_id,
        turn=facts.turn,
        country_id=facts.country_id,
        seat=seat,
        persona=persona,
        trust_band=trust_band,
        last_readback=last_readback,
        private_memories=memories,
        visible_facts=visible,
        legal_actions=legal,
        # 与既有君主链路共用同一坐标/控制权生成器，但公开图绝不能带战线接触面。
        global_map=build_mini_map(world, include_war_contacts=False),
        known_country_ids=known_ids,
        output_contract_version=OUTPUT_CONTRACT_VERSION,
        civ_enabled=ruleset_civ_enabled(world),
    )


def memo_context_for(
    view: CourtViewPackage, *, world: WorldState | None = None
) -> MemoContext:
    """把席位视图包适配为分型器需要的事实边界。

    导入方向固定为 ``court_state_compiler → memo_validator → domain``；
    分型器不反向依赖本模块，所以适配器住在这里。

    Args:
        view: :func:`compile_court_view` 的结果。
        world: 可选世界状态；生产调用传入后为军务提供与执行引擎一致的动员常量。

    Returns:
        :class:`MemoContext`。

    Raises:
        ValueError: ``view.seat`` 是 ``MONARCH``（君主走诏令链路，不发奏报）。
    """
    if view.seat is CourtSeat.MONARCH:
        raise ValueError(
            "\u541b\u4e3b\u4e0d\u53d1\u594f\u62a5\uff0c"
            "\u4e0d\u5e94\u6784\u9020 MemoContext"
        )

    military: dict[str, tuple[str, ...]] = {}
    diplomatic: dict[str, tuple[str, ...]] = {}
    if view.legal_actions is not None:
        military = {
            name: tuple(targets) for name, targets in view.legal_actions.main_military
        }
        diplomatic = {
            name: tuple(targets) for name, targets in view.legal_actions.diplomatic
        }

    vf = view.visible_facts
    gold = 0
    manpower = 0
    food = 0
    factions: frozenset[str] = frozenset()
    faction_mood_facts_available = False
    ranges: dict[str, tuple[float, float]] = {}
    mobilize_ratio_default: float | None = None
    mobilize_cost_per_troop: float | None = None
    mobilize_stability_cost: float | None = None
    # 文明层事实只从内政可见事实里取（不反手读 ``world``）：仪表盘列了什么，
    # 校验器就按什么判，否则会出现「仪表盘没列却被判合法」的错位。
    civ_on = False
    max_works = 0
    cell_keys: frozenset[str] = frozenset()
    tech_ids: frozenset[str] = frozenset()
    if isinstance(vf, FinanceVisibleFacts):
        gold = vf.ledger.treasury
        manpower = vf.manpower.available
        food = vf.ledger.food_stock
    elif isinstance(vf, InteriorVisibleFacts):
        manpower = vf.manpower.available
        food = vf.food_stock
        factions = frozenset(vf.faction_names)
        faction_mood_facts_available = vf.faction_mood_facts_available
        civ_on = vf.civ_enabled
        max_works = vf.max_proposed_works_per_turn
        cell_keys = frozenset(vf.buildable_cell_keys)
        tech_ids = frozenset(vf.researchable_tech_ids)
    elif isinstance(vf, WarVisibleFacts):
        manpower = vf.manpower.available
        ranges = dict(vf.commitment_ranges)
        if world is not None:
            mc = world.military_constants
            mobilize_ratio_default = float(mc.mobilize_ratio_default)
            mobilize_cost_per_troop = float(mc.mobilize_cost_per_troop)
            mobilize_stability_cost = float(mc.mobilize_stability_cost)

    return MemoContext(
        seat=view.seat,
        legal_military_actions=military,
        legal_diplomatic_actions=diplomatic,
        known_country_ids=frozenset(view.known_country_ids),
        known_faction_names=factions,
        faction_mood_facts_available=faction_mood_facts_available,
        prediction_horizon_turns=max(0, int(vf.max_turns) - int(vf.turn)),
        commitment_ranges=ranges,
        stock_gold=gold,
        stock_manpower=manpower,
        stock_food=food,
        mobilize_ratio_default=mobilize_ratio_default,
        mobilize_cost_per_troop=mobilize_cost_per_troop,
        mobilize_stability_cost=mobilize_stability_cost,
        civ_enabled=civ_on,
        max_proposed_works_per_turn=max_works,
        known_cell_keys=cell_keys,
        researchable_tech_ids=tech_ids,
    )


__all__ = [
    "FIXED_FACTION_NAMES",
    "OUTPUT_CONTRACT_VERSION",
    "SEAT_MEMORY_HORIZON_TURNS",
    "SEAT_MEMORY_MAX_CHARS",
    "SEAT_MEMORY_MAX_ENTRIES",
    "CivGrantRuleFact",
    "CourtViewPackage",
    "CourtVisibleFacts",
    "FinanceVisibleFacts",
    "ForeignVisibleFacts",
    "FrontFact",
    "HomeFacts",
    "InteriorVisibleFacts",
    "LedgerCountrySummary",
    "LedgerEntryFact",
    "LedgerFacts",
    "ManpowerFacts",
    "MilitaryFacts",
    "MonarchVisibleFacts",
    "ProposalFact",
    "RelationFact",
    "StateFacts",
    "WarDigest",
    "WarFact",
    "WarVisibleFacts",
    "compile_court_view",
    "compile_state_facts",
    "memo_context_for",
    "prune_seat_memories",
]
