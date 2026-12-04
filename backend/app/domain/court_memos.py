"""四类大臣奏报的判别联合（施工文档 §5.2）。

施工文档 §5.2：公共头至少保存席位、主张、判断、急迫度、忽略风险、呈君之言、
原始块、归一警告；专属结构覆盖独立提示词文档已有的机器字段。
**不得把四种专属字段塞进一个 **``dict[str, Any]``** 后到处字符串判断。**

机器字段名与取值域一律取自提示词专门文档《五席提示词全文》附录 A–D：

- 军务 A：``PROPOSED_ACTION_1..3`` / ``TARGET_1..3`` / ``PARAMETERS_1..3`` / ``BUDGET_REQUEST``
- 财政 B：``BUDGET_CEILING`` / ``DEFICIT_FORECAST`` / ``CUT_RECOMMENDATION`` / ``REVENUE_NOTE``
- 外务 C：``THREAT_RANKING`` / ``PROPOSED_DIPLOMATIC_1..2`` / ``REPUTATION_COST`` / ``BUDGET_REQUEST``
- 内政 D：``MOBILIZATION_LIMIT`` / ``STABILITY_FORECAST`` / ``FACTION_MOOD`` / ``LONG_TERM_NOTE``

本模块只定义 DTO。解析、校验、夹回与一次修复属 Commit 3
（``agents/memo_parser.py`` / ``agents/memo_validator.py`` / ``agents/minister_repair.py``），
本文件不实现任何解析逻辑。
"""
from __future__ import annotations

from enum import Enum
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.civ import WorksRequest
from app.domain.court import CourtSeat
from app.domain.enums import GovernmentStatus

# 自由文本字数上限（提示词文档附录 A–D 的硬性格式要求）。
# 施工文档 §5.2 把「文本上限」归给 ``memo_validator``（Commit 3）；超长在那里截断并记
# ``normalization_warnings``，因此本 DTO **不**把上限写成硬校验，只作为共享常量导出。
STANCE_MAX_CHARS: int = 40
ASSESSMENT_MAX_CHARS: int = 120
RISK_IF_IGNORED_MAX_CHARS: int = 80
TO_MONARCH_MAX_CHARS: int = 120
REVENUE_NOTE_MAX_CHARS: int = 80
CUT_REASON_MAX_CHARS: int = 40
REPUTATION_COST_MAX_CHARS: int = 60
LONG_TERM_NOTE_MAX_CHARS: int = 80

# 提示词文档附录 A 第 4 条：最多三组军事建议；附录 C 第 7 条：最多两条外交建议；
# 附录 C 第 12 条：威胁排序最多三个；附录 D 第 8 条：派系情绪最多三段。
WAR_MEMO_MAX_PROPOSALS: int = 3
FOREIGN_MEMO_MAX_PROPOSALS: int = 2
THREAT_RANKING_MAX_ENTRIES: int = 3
FACTION_MOOD_MAX_ENTRIES: int = 3


class _MemoBase(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# ---------------------------------------------------------------- 字段取值域枚举
class DeficitVerdict(str, Enum):
    """``DEFICIT_FORECAST`` 的 verdict 段（提示词文档附录 B 第 6 条，三选一、全大写）。"""

    SOLVENT = "SOLVENT"
    STRAINED = "STRAINED"
    CRISIS = "CRISIS"


class FactionAttitude(str, Enum):
    """``FACTION_MOOD`` 的态度段（提示词文档附录 D 第 8 条，三选一、全大写）。"""

    SUPPORT = "SUPPORT"
    UNEASY = "UNEASY"
    HOSTILE = "HOSTILE"


class LimitSource(str, Enum):
    """一条上限的来源（施工文档 §5.4 称病回退 + §12.1「未知项、退化来源」）。

    - ``MEMO``：来自本回合该席的奏报。
    - ``DEGRADED_STOCK``：该席称病，上限退化为回合初真实存量（等价于不设额外上限）。
    - ``UNKNOWN``：不知道。施工文档 §5.4：内政称病时稳定代价标记未知，**不伪造 0**。
    """

    MEMO = "MEMO"
    DEGRADED_STOCK = "DEGRADED_STOCK"
    UNKNOWN = "UNKNOWN"


# ---------------------------------------------------------------- §5.2 公共头
class _CourtMemoCommon(_MemoBase):
    """四类奏报的公共头（施工文档 §5.2）。

    ``seat`` 同时是判别联合的判别字段；子类以 ``Literal`` 钉死自己的取值。
    ``raw_block`` 保留模型原文块，``normalization_warnings`` 记归一警告（字段夹回等）。
    """

    seat: CourtSeat
    stance: str = ""
    assessment: str = ""
    urgency: int = Field(ge=1, le=5)
    risk_if_ignored: str = ""
    to_monarch: str = ""
    raw_block: str = ""
    normalization_warnings: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- 附录 A 军务
class WarMemoProposal(_MemoBase):
    """一组 ``PROPOSED_ACTION_n`` / ``TARGET_n`` / ``PARAMETERS_n``（提示词文档附录 A）。

    ``action`` 保存动作名原文，``target`` 保存目标 ID 原文（连括号一并照抄）；
    ``NONE`` 在解析层归一为 ``None``，本模型不做动作名合法性判定（那是旧校验器的墙）。
    """

    action: str = Field(min_length=1)
    target: str | None = None
    commitment: float | None = None


class WarMemo(_CourtMemoCommon):
    """军务奏报：动作由大臣选择；动员人力及其金钱/稳定后果由系统核算。"""

    seat: Literal[CourtSeat.WAR_MINISTER] = CourtSeat.WAR_MINISTER
    proposals: list[WarMemoProposal] = Field(
        default_factory=list, max_length=WAR_MEMO_MAX_PROPOSALS
    )
    budget_request_gold: int = Field(ge=0)
    budget_request_manpower: int = Field(ge=0)
    estimated_mobilization_gold: int | None = Field(default=None, ge=0)
    estimated_mobilization_stability_cost: float | None = Field(default=None, ge=0.0)


# ---------------------------------------------------------------- 附录 B 财政
class FinanceMemo(_CourtMemoCommon):
    """财政奏报：钱/人/粮上限、赤字预测、削减建议、收入说明（施工文档 §5.2）。"""

    seat: Literal[CourtSeat.FINANCE_MINISTER] = CourtSeat.FINANCE_MINISTER
    ceiling_gold: int = Field(ge=0)
    ceiling_manpower: int = Field(ge=0)
    ceiling_food: int = Field(ge=0)
    deficit_forecast_turns: int | None = Field(default=None, ge=0)
    deficit_verdict: DeficitVerdict
    cut_seat: CourtSeat | None = None
    cut_gold: int = Field(default=0, ge=0)
    cut_reason: str = ""
    revenue_note: str = ""

    @model_validator(mode="after")
    def _cut_seat_is_another_minister(self) -> "FinanceMemo":
        # 提示词文档附录 B 第 7 条：seat 只能填 WAR / FOREIGN / INTERIOR 或 NONE。
        if self.cut_seat is not None and self.cut_seat not in (
            CourtSeat.WAR_MINISTER,
            CourtSeat.FOREIGN_MINISTER,
            CourtSeat.INTERIOR_MINISTER,
        ):
            raise ValueError(
                "CUT_RECOMMENDATION seat must be WAR_MINISTER, FOREIGN_MINISTER, "
                f"INTERIOR_MINISTER or None; got {self.cut_seat.value}"
            )
        return self


# ---------------------------------------------------------------- 附录 C 外务
class ForeignMemoProposal(_MemoBase):
    """一行 ``PROPOSED_DIPLOMATIC_n``：「动作 | 对象国家ID | 内容」三段（提示词文档附录 C）。"""

    action: str = Field(min_length=1)
    target_country_id: str | None = None
    content: str = ""


class ForeignMemo(_CourtMemoCommon):
    """外务奏报：威胁排序、最多两条外交建议、声誉代价、经费请求（施工文档 §5.2）。"""

    seat: Literal[CourtSeat.FOREIGN_MINISTER] = CourtSeat.FOREIGN_MINISTER
    threat_ranking: list[str] = Field(
        default_factory=list, max_length=THREAT_RANKING_MAX_ENTRIES
    )
    proposals: list[ForeignMemoProposal] = Field(
        default_factory=list, max_length=FOREIGN_MEMO_MAX_PROPOSALS
    )
    reputation_cost: str = ""
    budget_request_gold: int = Field(ge=0)

    @model_validator(mode="after")
    def _threat_ranking_has_no_duplicates(self) -> "ForeignMemo":
        if len(set(self.threat_ranking)) != len(self.threat_ranking):
            raise ValueError(f"THREAT_RANKING must not repeat a country id: {self.threat_ranking}")
        return self


# ---------------------------------------------------------------- 附录 D 内政
class FactionMood(_MemoBase):
    """一段 ``FACTION_MOOD``：「派系名=态度」（提示词文档附录 D 第 8 条）。

    施工文档 §5.2 称其为「派系情绪占位」；机制 16 未实现前它只进纪要，不改任何数值。
    """

    faction: str = Field(min_length=1)
    attitude: FactionAttitude


class InteriorMemo(_CourtMemoCommon):
    """内政奏报：人力与稳定代价上限、稳定预测、派系情绪占位、长期说明（施工文档 §5.2）。

    提示词文档附录 D.0：第一步时内政是四席中唯一**没有** ``BUDGET_REQUEST`` 的一席；
    **第二步（Commit B1）已补上**，但它的语法与军务 / 外务两席不同：内政是
    ``gold_works`` + ``gold_research`` 两段，因此拆成两个属性，而不是复用军务的
    ``budget_request_gold``（冻结契约 §5.1「陷阱」）。五个新属性名由契约逐字冻结，
    两侧照抄，不许另起；文明层未开（``ruleset_id == ""``）时三行不入模板，全部取缺省值。
    """

    seat: Literal[CourtSeat.INTERIOR_MINISTER] = CourtSeat.INTERIOR_MINISTER
    mobilization_limit_manpower: int = Field(ge=0)
    mobilization_stability_cost: float = Field(ge=0.0, le=1.0)
    stability_forecast_turns: int | None = Field(default=None, ge=0)
    stability_verdict: GovernmentStatus
    faction_mood: list[FactionMood] = Field(
        default_factory=list, max_length=FACTION_MOOD_MAX_ENTRIES
    )
    long_term_note: str = ""
    # ---- 文明层三行（冻结契约 §5.1）。负数不是「不请款」，在 B 侧就地夹回 0。
    budget_request_gold_works: float = Field(default=0.0, ge=0.0)
    budget_request_gold_research: float = Field(default=0.0, ge=0.0)
    # 形状由 A 的 ``domain/civ.py`` 冻结；B 只解析与夹回，不做排队决策。
    proposed_works: list[WorksRequest] = Field(default_factory=list)
    # 空串 = NONE（不研）。不写成 ``str | None``：两种空值会让下游写两套判空。
    research_focus_tech: str = ""
    research_focus_share: float = Field(default=0.0, ge=0.0, le=1.0)


# ---------------------------------------------------------------- 判别联合
CourtMemo = Annotated[
    Union[WarMemo, FinanceMemo, ForeignMemo, InteriorMemo],
    Field(discriminator="seat"),
]
"""四类奏报的判别联合，判别字段为 ``seat``（施工文档 §5.2）。"""


# ---------------------------------------------------------------- 两条线
class AdvisoryLimits(_MemoBase):
    """今日臣下划下的两条线（施工文档 §7.1 ``CourtSessionResult.limits``、§12.1 第二段）。

    它们是**线不是墙**（施工文档 §2.4 / §8）：不得进入 ``action_validator.validate()``。

    字段语义（§5.4 称病回退 + §12.1「未知项、退化来源」）：

    - 财政称病：钱/人/粮上限退化为回合初真实存量，``finance_source=DEGRADED_STOCK``。
    - 内政称病：人力上限退化为现有预备人力；稳定代价标记未知
      （``stability_cost=None`` 且 ``stability_cost_source=UNKNOWN``），**不伪造 0**。
    """

    finance_gold: int | None = Field(default=None, ge=0)
    finance_manpower: int | None = Field(default=None, ge=0)
    finance_food: int | None = Field(default=None, ge=0)
    finance_source: LimitSource = LimitSource.UNKNOWN
    interior_manpower: int | None = Field(default=None, ge=0)
    interior_source: LimitSource = LimitSource.UNKNOWN
    stability_cost: float | None = Field(default=None, ge=0.0, le=1.0)
    stability_cost_source: LimitSource = LimitSource.UNKNOWN

    @model_validator(mode="after")
    def _unknown_must_not_be_faked_as_zero(self) -> "AdvisoryLimits":
        if self.stability_cost_source is LimitSource.UNKNOWN and self.stability_cost is not None:
            raise ValueError(
                "stability_cost_source=UNKNOWN must carry stability_cost=None "
                "(施工文档 §5.4: 稳定代价标记未知，不伪造 0)"
            )
        if self.stability_cost_source is not LimitSource.UNKNOWN and self.stability_cost is None:
            raise ValueError(
                "a known stability_cost_source must carry a numeric stability_cost"
            )
        return self


__all__ = [
    "ASSESSMENT_MAX_CHARS",
    "AdvisoryLimits",
    "CUT_REASON_MAX_CHARS",
    "CourtMemo",
    "DeficitVerdict",
    "FACTION_MOOD_MAX_ENTRIES",
    "FOREIGN_MEMO_MAX_PROPOSALS",
    "FactionAttitude",
    "FactionMood",
    "FinanceMemo",
    "ForeignMemo",
    "ForeignMemoProposal",
    "InteriorMemo",
    "LONG_TERM_NOTE_MAX_CHARS",
    "LimitSource",
    "REPUTATION_COST_MAX_CHARS",
    "REVENUE_NOTE_MAX_CHARS",
    "RISK_IF_IGNORED_MAX_CHARS",
    "STANCE_MAX_CHARS",
    "THREAT_RANKING_MAX_ENTRIES",
    "TO_MONARCH_MAX_CHARS",
    "WAR_MEMO_MAX_PROPOSALS",
    "WarMemo",
    "WarMemoProposal",
    "WorksRequest",
]
