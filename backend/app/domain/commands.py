"""TurnCommandSet / MilitaryCommand / DiplomaticCommand（契约 3.1.6）。

命令对象为引擎唯一入口；一旦写入 `commands` 表即为"冻结"。本步（步骤 3）尚
无 LLM，以 :func:`TurnCommandSet.hold_stub` 生成全国 HOLD 模板命令，驱动回合推进。
"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.court import MINISTER_SEATS, CourtRuling, CourtSeat, RulingDisposition
from app.domain.enums import DiplomaticAction, MilitaryAction

STUB_AGENT_CALL_ID = "stub_hold"


class MilitaryCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: MilitaryAction
    target_id: Optional[str] = None
    commitment: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    # v1.35.3：展示用目标原文。引擎内部以 Region / Front 为语义单位，因此
    # target_id 会把 AI 填的格坐标翻译成 front_xxx / 地区 ID；这些内部 ID
    # 一旦直接显示到战报与诊断里就是乱码。这里原样保留 AI 当时选的坐标，
    # 仅供展示，不参与任何引擎计算（为空时回退到 target_id）。
    target_display: Optional[str] = None


class DiplomaticCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: DiplomaticAction
    target_country_id: Optional[str] = None
    payload: dict[str, Any] = Field(default_factory=dict)


class TurnCommandSet(BaseModel):
    """一个国家一回合的完整命令集（施工文档 3.1.6）。"""

    model_config = ConfigDict(extra="forbid")

    turn: int = Field(ge=1)
    country_id: str = Field(min_length=1)
    assessment: str = Field(default="", max_length=120)
    strategic_goal: str = Field(default="", max_length=400)
    # v1.35：主军事动作从 1 个增加到最多 3 个，可分别针对不同目标。引擎内部按顺序依次执行列表中的每个命令。
    military: list[MilitaryCommand] = Field(min_length=1, max_length=3)
    diplomatic: list[DiplomaticCommand] = Field(default_factory=list)
    public_message: Optional[str] = Field(default=None, max_length=400)
    degraded: bool = False
    source_agent_call_id: str = Field(min_length=1)
    # v2.0 五席朝廷（施工文档 §5.5）：``<DECISION>`` 附加三行的归一结果。
    # §2.1 不变量：旧 TurnCommandSet 与动作接口不推倒——本字段默认 None，
    # court_enabled=false 时完全不参与，且旧 payload 反序列化不受影响。
    court_ruling: Optional[CourtRuling] = None

    @field_validator("military", mode="before")
    @classmethod
    def _military_accepts_single_legacy_value(cls, v: Any) -> Any:
        # v1.35 前的旧调用方（包含测试套件）会传入单个 dict 或 MilitaryCommand（非列表），
        # 兼容地把它包装成单元素列表。真正的列表输入原样放行。
        if isinstance(v, (list, tuple)):
            return list(v)
        if isinstance(v, (dict, MilitaryCommand)):
            return [v]
        return v

    @field_validator("diplomatic")
    @classmethod
    def _diplomatic_at_most_two(cls, v: list[DiplomaticCommand]) -> list[DiplomaticCommand]:
        # 施工文档 3.1.6：外交命令 0..2
        if len(v) > 2:
            raise ValueError("diplomatic commands must be at most 2")
        return v

    @property
    def primary_military(self) -> MilitaryCommand:
        """向后兼容的便捷属性：取本回合第 1 个主军事动作。"""
        return self.military[0]

    def _seats_with(self, disposition: RulingDisposition) -> tuple[CourtSeat, ...]:
        if self.court_ruling is None:
            return ()
        return tuple(
            seat
            for seat in MINISTER_SEATS
            if self.court_ruling.disposition_of(seat) is disposition
        )

    @property
    def adopted_seats(self) -> tuple[CourtSeat, ...]:
        """本回合被君主明确采纳的席位（按 MINISTER_SEATS 固定顺序）。

        Returns:
            tuple[CourtSeat, ...]: 没有裁断时返回空元组。
        """
        return self._seats_with(RulingDisposition.ADOPTED)

    @property
    def rejected_seats(self) -> tuple[CourtSeat, ...]:
        """本回合被君主明确驳回的席位（按 MINISTER_SEATS 固定顺序）。

        §5.5：阳奉阴违只对明确 ``REJECTED`` 的席位判定；``UNSTATED`` 不算驳回。
        把这一读取集中在契约对象上，避免 Commit 6 在多处重写同一句判定。

        Returns:
            tuple[CourtSeat, ...]: 没有裁断时返回空元组。
        """
        return self._seats_with(RulingDisposition.REJECTED)

    def with_court_ruling(self, ruling: Optional[CourtRuling]) -> "TurnCommandSet":
        """返回附上裁断的副本——§5.5 归一结果的唯一挂载点。

        §2 不变量「命令冻结后不覆写」：这里走 ``model_copy`` 产出新对象，
        不对已冻结的命令就地赋值。

        Args:
            ruling: 已归一的裁断；``None`` 表示不附加。

        Returns:
            TurnCommandSet: 附好裁断的新命令集；``ruling`` 为 ``None`` 时原样返回自身。
        """
        if ruling is None:
            return self
        return self.model_copy(update={"court_ruling": ruling})

    @classmethod
    def hold_stub(cls, turn: int, country_id: str) -> "TurnCommandSet":
        """无 LLM 情境下的默认 HOLD 模板命令（仅供步骤 3 模拟推进使用）。"""
        return cls(
            turn=turn,
            country_id=country_id,
            assessment="[template HOLD]",
            strategic_goal="维持阵地",
            military=[MilitaryCommand(action=MilitaryAction.HOLD)],
            diplomatic=[],
            public_message=None,
            degraded=False,
            source_agent_call_id=STUB_AGENT_CALL_ID,
        )
