"""DomainEvent / AgentCall / Snapshot / EventVisibility（施工文档 3.1.7 + 14.2 + 14.3）。

契约字段与字段度量均与上游一致，未新增字段。`EventVisibility` 以引导型 Pydantic 模型实现 GOD /
PUBLIC / 列举国家可见三种取值，保证可序列化与前端导入对齐（契约 3.1.7）。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.court import CourtSeat, CourtWave, SeatOutcome
from app.domain.enums import AgentCallStatus, EventDomain, TurnPhase


def _new_id() -> str:
    return uuid.uuid4().hex


def _now() -> datetime:
    return datetime.now(timezone.utc)


class EventVisibility(BaseModel):
    """一个事件的可见性（施工文档 3.1.7）。

    - ``mode="god"``：仅 GOD_VIEW 可见；枚举实例化时 ``country_ids`` 必为空。
    - ``mode="public"``：全世界可见；同上。
    - ``mode="restricted"``：仅 ``country_ids`` 列出的国家可见（向 GOD_VIEW 仍可见）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["god", "public", "restricted"]
    country_ids: tuple[str, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _check_shape(self) -> "EventVisibility":
        if self.mode == "restricted" and not self.country_ids:
            raise ValueError("restricted visibility requires at least one country_id")
        if self.mode in ("god", "public") and self.country_ids:
            raise ValueError(f"mode={self.mode} must not include country_ids")
        return self

    def is_visible_to(self, country_id: Optional[str]) -> bool:
        """判断本事件对某国视角是否可见（``country_id=None`` 为 GOD_VIEW）。"""
        if country_id is None:  # GOD_VIEW
            return True
        if self.mode == "public":
            return True
        if self.mode == "god":
            return False
        return country_id in self.country_ids

    @classmethod
    def god(cls) -> "EventVisibility":
        return cls(mode="god")

    @classmethod
    def public(cls) -> "EventVisibility":
        return cls(mode="public")

    @classmethod
    def restricted(cls, country_ids: list[str]) -> "EventVisibility":
        return cls(mode="restricted", country_ids=tuple(sorted(set(country_ids))))


class DomainEvent(BaseModel):
    """领域事件（契约 3.1.7）。`sequence` 为同回合内的递增序号，用于确定性回放。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=_new_id)
    simulation_id: str
    turn: int = Field(ge=0)
    sequence: int = Field(ge=0)  # 本回合内递增（什么时候写入即什么序号）
    phase: TurnPhase
    domain: EventDomain
    type: str = Field(min_length=1, max_length=120)
    actor_country_ids: list[str] = Field(default_factory=list)
    subject_ids: list[str] = Field(default_factory=list)
    description: str = Field(default="", max_length=2000)
    numeric_impact: dict[str, Any] = Field(default_factory=dict)
    source_command_id: Optional[str] = None
    visibility: EventVisibility
    created_at: datetime = Field(default_factory=_now)


class AgentCall(BaseModel):
    """LLM 调用记录（契约 3.1.7）。本步（步骤 3）尚无 LLM，仅定义型与阶段机。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=_new_id)
    simulation_id: str
    turn: int = Field(ge=0)
    country_id: str
    status: AgentCallStatus
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    raw_response: str = ""
    parse_errors: list[str] = Field(default_factory=list)
    # —— 可导出诊断字段（新增，均有默认值，旧快照/旧行仍可反序列化）。
    # 目的：出现“下一回合失败”时能把 prompt 与 AI 原文完整导出排查。
    prompt_system: str = ""
    prompt_user: str = ""
    model: str = ""
    validation_code: str = ""
    repair_prompt: str = ""
    raw_response_repair: str = ""
    repair_used: bool = False
    # §6.5：实际传输形态（plain_text_single_message / system_plus_user）。
    transport_profile: str = ""
    latency_ms: int = Field(default=0, ge=0)
    # —— v2.0 五席朝廷（施工文档 §5.1）。全部有默认值：旧快照与旧数据库行仍可反序列化，
    # 且单领袖路径（court_enabled=false）下这些字段保持空值，不影响任何既有断言。
    # §5.1：不新建一张「大臣调用表」，复用 AgentCall，靠 seat/wave 区分。
    seat: CourtSeat | None = None
    wave: CourtWave | None = None
    court_session_id: str = ""
    parsed_payload: dict[str, Any] = Field(default_factory=dict)
    seat_outcome: SeatOutcome | None = None
    created_at: datetime = Field(default_factory=_now)

    @classmethod
    def stub_template(cls, simulation_id: str, turn: int, country_id: str) -> "AgentCall":
        """为步骤 3 的无 LLM 模板命令创建占位记录（status=COMPLETED，无真实调用）。"""
        return cls(
            simulation_id=simulation_id,
            turn=turn,
            country_id=country_id,
            status=AgentCallStatus.COMPLETED,
            raw_response="[template HOLD, no LLM call]",
        )


class Snapshot(BaseModel):
    """回合末快照（施工文档 14.3）。``payload_json`` 为 WorldState.model_dump_json()。"""

    model_config = ConfigDict(extra="forbid")

    simulation_id: str
    turn: int = Field(ge=0)
    payload_json: str = Field(min_length=2)
    created_at: datetime = Field(default_factory=_now)
