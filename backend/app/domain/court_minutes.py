"""朝议纪要契约（施工文档 §12.1）。

施工文档 §12.1 规定 ``CourtMinute`` 必须包含五段：奏报摘要、两条线、君主裁断、
越线与偏移、信任回读与人事更替。本模块只定义数据形状；
组装、排序、渲染与写入属 Commit 8（``engine/court_minutes.py`` 与 API 层）。

存储位置（§12.1）：与事件同一事务写入，按 ``(simulation_id, turn, country_id)`` 可查。
可见性（§12.1）：纪要默认只对本国与上帝视角可见；裁剪在 API 层完成，不在本模型。
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.court import (
    MINISTER_SEATS,
    CourtSeat,
    ReplacementRecord,
    RulingDisposition,
    SeatOutcome,
    TrustReadback,
)
from app.domain.court_memos import AdvisoryLimits
from app.domain.execution import AdvisoryLineReport, ExecutionDeviation


class _MinuteBase(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class MemoSummary(_MinuteBase):
    """[契约缺口] 纪要里的单席奏报摘要（施工文档 §12.1 第一段）。

    §12.1：「四席按急迫度降序；同急迫度按固定席位顺序；称病、修复、字段夹回不得省略。」

    - ``outcome`` 承载「称病」（``SICK``）与「修复」（``REPAIRED``），不得省略。
    - ``normalization_warnings`` 承载「字段夹回」痕迹。
    - ``urgency`` 允许为 ``None``：称病席位本回合没有急迫度，不得伪造一个。

    字段清单取自 §12.1 与提示词文档附录 E ``[COURT_MEMOS]`` 的六行结构，待设计确认。
    """

    seat: CourtSeat
    outcome: SeatOutcome
    urgency: int | None = Field(default=None, ge=1, le=5)
    stance: str = ""
    assessment: str = ""
    request_or_limit_lines: list[str] = Field(default_factory=list)
    risk_if_ignored: str = ""
    to_monarch: str = ""
    normalization_warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _sick_seat_has_no_urgency(self) -> "MemoSummary":
        if self.outcome is SeatOutcome.SICK and self.urgency is not None:
            raise ValueError(
                f"seat {self.seat.value} is SICK and must not report an urgency "
                "(施工文档 §2.5: 失败不造假)"
            )
        return self


class CourtRulingSummary(_MinuteBase):
    """[契约缺口] 纪要里的君主裁断段（施工文档 §12.1 第三段）。

    §12.1：「采纳/驳回/未说明席位、官方命令、理由、旧校验修复/HOLD 状态」。
    §5.5：理由超长只截断纪要副本——截断发生在这里，``reason_truncated`` 留痕。
    """

    dispositions: dict[CourtSeat, RulingDisposition] = Field(default_factory=dict)
    official_command_id: str = ""
    reason: str = ""
    reason_truncated: bool = False
    validation_repair_used: bool = False
    hold_downgraded: bool = False

    @model_validator(mode="after")
    def _covers_four_ministers_only(self) -> "CourtRulingSummary":
        if CourtSeat.MONARCH in self.dispositions:
            raise ValueError("ruling summary must not carry a disposition for MONARCH")
        missing = [s.value for s in MINISTER_SEATS if s not in self.dispositions]
        if missing:
            raise ValueError(f"ruling summary is missing dispositions for: {missing}")
        return self


class CourtMinute(_MinuteBase):
    """一国一回合的朝议纪要（施工文档 §12.1，字段清单逐条照录）。

    本模型不包含任何内部概率阈值、执念真值与候补池信息（§10.2 / §17.3）。
    """

    id: str = Field(min_length=1)
    simulation_id: str = Field(min_length=1)
    turn: int = Field(ge=0)
    country_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    memo_summaries: list[MemoSummary] = Field(default_factory=list)
    # 字段名逐字照录 §12.1 推荐 DTO 的 ``advisory_lines``（类型仍为 AdvisoryLimits）。
    advisory_lines: AdvisoryLimits
    ruling: CourtRulingSummary
    line_report: AdvisoryLineReport
    deviations: list[ExecutionDeviation] = Field(default_factory=list)
    # D-215：终局目标结果并入第四段（越线/执行结果），不新增第六段。
    reign_goal_result_line: str = ""
    readbacks: list[TrustReadback] = Field(default_factory=list)
    replacements: list[ReplacementRecord] = Field(default_factory=list)
    # 文明层：本国本回合的时代跃迁（机制 11），属纪要第 1 段。
    # 空串 = 本回合没跃迁，或本局未开文明层；旧局纪要因此逐字节不变。
    #
    # 为何**不**做第六份 ``MemoSummary``：``_one_summary_per_minister`` 只容四席，
    # 且时代跃迁不是谁的奏报——它是世界自己发生的事，挂到某一席名下会把「谁说过什么」
    # 与「什么真的发生了」搅成一团。
    era_transition_line: str = ""
    ledger_change_lines: list[str] = Field(default_factory=list, max_length=2)
    created_at: datetime

    @model_validator(mode="after")
    def _one_summary_per_minister(self) -> "CourtMinute":
        seats = [s.seat for s in self.memo_summaries]
        if CourtSeat.MONARCH in seats:
            raise ValueError("memo_summaries must not include MONARCH")
        if len(set(seats)) != len(seats):
            raise ValueError(f"memo_summaries must hold one entry per seat, got {seats}")
        return self


__all__ = [
    "CourtMinute",
    "CourtRulingSummary",
    "MemoSummary",
]
