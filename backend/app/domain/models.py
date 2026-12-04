"""领域实体模型——严格对应施工文档 3.1.2 – 3.1.5 与 3.1.7。

本模块仅可依赖 pydantic 与标准库；绝不得 import FastAPI / SQLAlchemy / HTTP 客户端（施工文档第 4 节模块边界）。
字段名、类型、默认值一律不得修改——直接影响契约。

Battle / BattleInputs 在本步仅定义已明确命名的字段（施工文档 3.1.5 + 11.1–11.4 命中项）；
施工文档 8.5–8.6 的 quality/morale/supply/terrain/fortification 等倍率字段将在步骤 7（Package F）时作为新增字段接入。
不属于契约重命名。

不包含：DomainEvent / AgentCall / Snapshot——属步骤 3（events、persistence）与步骤 5（agents）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.advisories import (
    DEFAULT_ADVISORIES,
    DEFAULT_DISCOURAGED_ACTIONS,
)
from app.domain.enums import (
    AgentCallStatus,
    BattleOutcome,
    EventDomain,
    EventVisibility,
    GovernmentStatus,
    IntelSource,
    MilitaryAction,
    ProposalStatus,
    RegionControlStatus,
    SimulationStatus,
    Terrain,
    TreatyType,
    TurnPhase,
    WarGoalType,
    WarStatus,
)

# 归一化数值类型别名（施工文档 3.1 首行：归一化 float 0.0–1.0，金额与兵力 int）
Unit = Annotated[float, Field(ge=0.0, le=1.0)]
Count = Annotated[int, Field(ge=0)]
FortLevel = Annotated[int, Field(ge=0, le=4)]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class _Base(BaseModel):
    """共享 Pydantic 配置：严格额外字段、禁止隐式拷贝时遇到未知字段。”"""

    model_config = ConfigDict(extra="forbid", frozen=False, validate_assignment=True)


# ---------------------------------------------------------------- 3.1.3 Persona
class Persona(_Base):
    """Country.persona 子对象。字段名与施工文档 3.1.3 一致。"""

    risk_tolerance: Unit
    diplomatic_style: str = Field(min_length=1, max_length=32)
    aggression: Unit
    honor_commitments: Unit


# ---------------------------------------------------------------- 3.1.2 Simulation
class Simulation(_Base):
    id: str = Field(min_length=1)
    scenario_id: str = Field(min_length=1)
    status: SimulationStatus = SimulationStatus.CREATED
    current_turn: int = Field(default=0, ge=0)
    # v2.0 第二步：上限从 50 抬到 ``MAX_TURNS_LIMIT``（§6.1）。**默认值仍是 50**，
    # 旧场景与旧快照零行为变化。上限本身改由下方校验器把关，原因见那里的注释。
    max_turns: int = Field(default=50, ge=1)
    random_seed: int
    created_at: datetime = Field(default_factory=_utcnow)

    @field_validator("max_turns")
    @classmethod
    def _max_turns_within_limit(cls, v: int) -> int:
        """把上限收在 ``MAX_TURNS_LIMIT``（§6.1）。

        **为何不写成 ****`le=MAX_TURNS_LIMIT`**：``constants → court → models`` 已经是
        一条现成的依赖链（``constants`` 导入 ``court``，``court`` 导入本模块的
        ``Persona``）。在本模块顶部 import ``constants`` 会把它闭合成环，整个
        ``app.domain`` 包就导不进来了。而把数字 1000 在这里再拄一份，正是
        ``api/simulations.py`` 那处硬编码（X-A-1）的毛病——两份上限早晚走叉。

        所以改为校验时惰性 import：那一刻两个模块都已装载完毕，取的是 ``sys.modules``
        里的现成对象，无额外开销，且全仓只有**一份**上限定义。

        代价：这一条边界不再出现在 JSON schema 里（``ge=1`` 仍在）。
        """
        from app.domain.constants import MAX_TURNS_LIMIT

        if v > MAX_TURNS_LIMIT:
            raise ValueError(f"max_turns must be <= {MAX_TURNS_LIMIT}")
        return v


# ---------------------------------------------------------------- 3.1.3 Country
class Country(_Base):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    color: str = Field(pattern=r"^#[0-9A-Fa-f]{6}$")
    treasury: int = Field(ge=0)
    income_per_turn: int = 0  # 首回合前为 0；可为负（深赤字时已处理）
    food_stock: int = Field(ge=0)
    industry: Unit
    stability: Unit
    war_exhaustion: Unit = 0.0
    diplomatic_reputation: Unit
    manpower_available: Count
    manpower_mobilized: Count = 0
    military_quality: Unit
    logistics_capacity: float = Field(ge=0.0)
    capital_region_id: str = Field(min_length=1)
    government_status: GovernmentStatus = GovernmentStatus.STABLE
    # §11.18: True once domestic.government_crisis has ever fired for this country (any war).
    # Used by state_compiler to align negotiation_pressure band with engine behaviour.
    government_crisis_ever_triggered: bool = False
    # v1.20 第三步：0 控制格 = 已出局。出局国不再参与决策（不再消耗 LLM 调用）。
    eliminated: bool = False
    persona: Persona
    # 规则改动（v1.14）：删除“长期目标 / 红线”及其挑选算法（按侵略倾向加权抽 1 条、
    # 按国力分池抽 1 条、加载时截断到 1 条），改为两份**全局统一**的清单：
    # 建议事项 / 不建议的事项。两份清单对所有国家完全一致，且完整下发给每个国家。
    advisories: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ADVISORIES), min_length=1
    )
    discouraged_actions: list[str] = Field(
        default_factory=lambda: list(DEFAULT_DISCOURAGED_ACTIONS), min_length=1
    )

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy_goal_fields(cls, data):
        """兼容旧存档 / 旧场景：忽略已删除的 long_term_goals / red_lines 字段。

        _Base 配置为 extra="forbid"，若不剔除，v1.13 及之前的快照与前端场景
        都会在加载时直接报错。剔除后落到上面的默认值，即全局统一清单。
        """
        if isinstance(data, dict) and (
            "long_term_goals" in data or "red_lines" in data
        ):
            data = {
                k: v
                for k, v in data.items()
                if k not in ("long_term_goals", "red_lines")
            }
        return data

    readiness: Unit
    morale: Unit


# ---------------------------------------------------------------- 3.1.4 Region
class Region(_Base):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    owner_country_id: str = Field(min_length=1)
    controller_country_id: str | None = None  # 默认 = owner（validator 回填）
    population: Count
    food_output: Count
    industrial_output: Count
    terrain: Terrain
    fortification_level: FortLevel = 0
    infrastructure: Unit
    # §8.2 修订：和平期前沿驻军（REINFORCE_FRONT 针对边境地区时存入；开战建立前线时并入前线部署）
    garrison: Count = 0
    neighbors: list[str] = Field(default_factory=list)
    control_status: RegionControlStatus = RegionControlStatus.NORMAL
    occupation_turns: int = Field(default=0, ge=0)
    geometry: list[list[float]] = Field(min_length=3)
    # ---- v1.1 六边形地图升级（施工规格 §25.4）----
    # 三者均可选/带默认值，向后兼容：旧场景缺省这些字段时行为完全不变。
    # hex_center：Region 质心所在六边形格的精确轴向坐标 [q, r]，供状态编译器/提示词使用（§25.6）。
    hex_center: list[int] | None = None
    # hex_cells：聚合前的全部六边形格子坐标，仅供前端渲染使用，不得进入提示词（§25.4/§25.6）。
    hex_cells: list[list[int]] | None = None
    # border_features：邻接地区 ID -> 边界地形标签列表（如“山地屏障”“海岸走廊”），仅用于文案（§25.5）。
    border_features: dict[str, list[str]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _geometry_shape(self) -> "Region":
        for i, pt in enumerate(self.geometry):
            if len(pt) != 2:
                raise ValueError(f"geometry[{i}] must be [x, y]; got length {len(pt)}")
        # neighbors 不得自环
        if self.id in self.neighbors:
            raise ValueError(f"region {self.id!r} lists itself in neighbors")
        if self.hex_center is not None and len(self.hex_center) != 2:
            raise ValueError("hex_center must be [q, r]")
        if self.hex_cells is not None:
            for i, cell in enumerate(self.hex_cells):
                if len(cell) != 2:
                    raise ValueError(f"hex_cells[{i}] must be [q, r]; got length {len(cell)}")
        return self


# ---------------------------------------------------------------- 3.1.5 War / WarGoal
class WarGoal(_Base):
    type: WarGoalType
    target_country_id: str = Field(min_length=1)
    target_region_id: str | None = None
    reparations_amount: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _take_region_requires_target(self) -> "WarGoal":
        if self.type is WarGoalType.TAKE_REGION and not self.target_region_id:
            raise ValueError("TAKE_REGION war goal must include target_region_id")
        if self.type is WarGoalType.REPARATIONS and self.reparations_amount is None:
            raise ValueError("REPARATIONS war goal must include reparations_amount")
        return self


class War(_Base):
    id: str = Field(min_length=1)
    attackers: list[str] = Field(min_length=1)
    defenders: list[str] = Field(min_length=1)
    casus_belli: str = Field(min_length=1)
    war_goals: list[WarGoal] = Field(min_length=1, max_length=2)
    start_turn: int = Field(ge=0)
    status: WarStatus = WarStatus.ACTIVE
    front_ids: list[str] = Field(default_factory=list)
    total_casualties_by_country: dict[str, int] = Field(default_factory=dict)
    war_score_by_country: dict[str, float] = Field(default_factory=dict)
    peace_offer_ids: list[str] = Field(default_factory=list)
    end_turn: int | None = Field(default=None, ge=0)


# ---------------------------------------------------------------- 3.1.5 Front / FrontDeployment
class FrontDeployment(_Base):
    front_id: str = Field(min_length=1)
    country_id: str = Field(min_length=1)
    troops: Count
    readiness: Unit
    morale: Unit
    supply: Unit
    entrenchment: Unit


class Front(_Base):
    id: str = Field(min_length=1)
    war_id: str = Field(min_length=1)
    side_a_countries: list[str] = Field(min_length=1)
    side_b_countries: list[str] = Field(min_length=1)
    border_regions_a: list[str] = Field(min_length=1)
    border_regions_b: list[str] = Field(min_length=1)
    deployment_by_country: dict[str, int] = Field(default_factory=dict)
    supply_by_country: dict[str, float] = Field(default_factory=dict)
    entrenchment_by_country: dict[str, float] = Field(default_factory=dict)
    # Step 7 追加：前线级 readiness / morale（§9 假设：国家基线继承后独立演化）
    readiness_by_country: dict[str, float] = Field(default_factory=dict)
    morale_by_country: dict[str, float] = Field(default_factory=dict)
    last_battle_result: BattleOutcome | None = None
    # 第 4 步追加：格层边境自动生成（§27.2 行 4）。仅 hex_warfare=true 时由
    # engine.hexwar.sync_hex_front_borders 逐回合刷新；region 模式恒为空列表，
    # 不改变既有语义。
    border_cells_a: list[str] = Field(default_factory=list)
    border_cells_b: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- 3.1.5 Battle / BattleInputs
class BattleInputs(_Base):
    """BattleInputs —— 施工文档 3.1.5 + 11.1 / 11.2 已明确命名的字段。

    步骤 7（Package F）将依据上游 8.5–8.6 接入：quality_factor、morale_factor、
    supply_factor、terrain_factor、fortification_factor、operation_factor 等。新增字段
    不属于契约修改。
    """

    committed_troops: dict[str, int] = Field(default_factory=dict)   # country_id -> troops
    defending_troops: dict[str, int] = Field(default_factory=dict)
    # 11.1 因子
    intelligence_factor: float = Field(ge=0.90, le=1.10)
    intelligence_factor_reason: str = ""
    posture_factor: float = Field(ge=0.80, le=1.20)
    posture_factor_reason: str = ""
    # 11.2 惊喜项
    surprise_bonus: float = Field(ge=-0.15, le=0.20)
    surprise_bonus_items: list[dict[str, float | str]] = Field(default_factory=list)


class Battle(_Base):
    id: str = Field(min_length=1)
    turn: int = Field(ge=1)
    front_id: str = Field(min_length=1)
    war_id: str = Field(min_length=1)
    target_region_id: str = Field(min_length=1)
    attacker_countries: list[str] = Field(min_length=1)
    defender_countries: list[str] = Field(min_length=1)
    action: MilitaryAction
    commitment: float = Field(ge=0.0, le=1.0)
    inputs: BattleInputs
    combat_score: float
    power_ratio: float = Field(ge=0.0)
    surprise_bonus: float = Field(ge=-0.15, le=0.20)
    # v1.37 修复：hexwar._resolve_cell_battle 已将战场噪声幅度放宽到 ±0.28，
    # 而这里还卡在 ±0.18，导致噪声超过 0.18 时整个回合以
    # TurnTransactionError 回滚（“Input should be less than or equal to 0.18”）。
    # 给上限留一点余量，以后调幅度不再需要同步改模型。
    seeded_random: float = Field(ge=-0.30, le=0.30)
    rng_seed: int
    outcome: BattleOutcome
    attacker_losses: Count
    defender_losses: Count
    control_changed: bool


# ---------------------------------------------------------------- 3.1.7 Other entities
class Proposal(_Base):
    id: str = Field(min_length=1)
    type: str = Field(min_length=1)  # DiplomaticAction value
    sender: str = Field(min_length=1)
    recipients: list[str] = Field(min_length=1)
    terms: dict[str, object] = Field(default_factory=dict)
    status: ProposalStatus = ProposalStatus.PENDING
    created_turn: int = Field(ge=0)
    expires_turn: int = Field(ge=0)
    is_secret: bool = False
    # v1.35：外交提议附带的说明文字（发起国的 payload.content），
    # 需原样送到对方提议提醒里，以前只存事件日志，对方提示里看不到。
    content: str | None = None

    @model_validator(mode="after")
    def _expires_after_created(self) -> "Proposal":
        if self.expires_turn < self.created_turn:
            raise ValueError("expires_turn must be >= created_turn")
        return self


class Agreement(_Base):
    """条约（施工文档 3.1.7）。初始条约以本模型存入场景。"""

    id: str = Field(min_length=1)
    type: TreatyType
    parties: list[str] = Field(min_length=2)
    start_turn: int = Field(ge=0)
    end_turn: int | None = Field(default=None, ge=0)
    terms: dict[str, object] = Field(default_factory=dict)
    active: bool = True


class PeaceOffer(_Base):
    sender: str = Field(min_length=1)
    recipients: list[str] = Field(min_length=1)
    ceasefire_now: bool
    territorial_terms: list[str] = Field(default_factory=list)
    reparations: int = Field(default=0, ge=0)
    treaty_duration: int | None = Field(default=None, ge=0)
    public_or_secret: str = Field(pattern=r"^(public|secret)$")
    expires_turn: int = Field(ge=0)


class IntelEstimate(_Base):
    observer_country_id: str = Field(min_length=1)
    subject_type: str = Field(min_length=1)
    subject_id: str = Field(min_length=1)
    metric: str = Field(min_length=1)
    estimated_min: float
    estimated_max: float
    confidence: Unit
    source: IntelSource
    observed_turn: int = Field(ge=0)

    @model_validator(mode="after")
    def _range(self) -> "IntelEstimate":
        if self.estimated_min > self.estimated_max:
            raise ValueError("estimated_min must be <= estimated_max")
        return self


# ---------------------------------------------------------------- 预留引用（主使用者为后续步骤）
# EventDomain / TurnPhase / SimulationStatus / AgentCallStatus 已自 enums 导入，保留可导出。
__all__ = [
    "AgentCallStatus",
    "Agreement",
    "Battle",
    "BattleInputs",
    "BattleOutcome",
    "Country",
    "EventDomain",
    "EventVisibility",
    "Front",
    "FrontDeployment",
    "GovernmentStatus",
    "IntelEstimate",
    "IntelSource",
    "MilitaryAction",
    "PeaceOffer",
    "Persona",
    "Proposal",
    "ProposalStatus",
    "Region",
    "RegionControlStatus",
    "Simulation",
    "SimulationStatus",
    "Terrain",
    "TreatyType",
    "TurnPhase",
    "War",
    "WarGoal",
    "WarGoalType",
    "WarStatus",
]
