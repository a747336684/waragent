"""朝廷领域模型（施工文档 §4.1 / §4.2 / §5.5 / §10.1 / §11）。

本模块只依赖 pydantic、标准库与 ``app.domain.{enums,models}``；
绝不得 import FastAPI / SQLAlchemy / HTTP 客户端（施工文档第四节模块边界）。

施工文档 §4 首句要求：朝廷模型集中在本文件，不散进 ``models.py``。
字段名、枚举取值一律为契约，不得重命名（施工文档 §2「不可破坏的不变量」）。

本文件中标注 ``[契约缺口]`` 的模型，其字段清单在施工文档中未逐条给出；
此处按施工文档正文的散文描述取**最小必要字段集**，并已在 ``PROJECT_STATE.md``
的「待确认契约」一节逐条列出，等待设计确认后再定稿。
"""
from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.models import Persona


class _CourtBase(BaseModel):
    """朝廷模型共享 Pydantic 配置：禁止未知字段，赋值时同样校验。"""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# ---------------------------------------------------------------- §4.1 枚举
class CourtSeat(str, Enum):
    """五席（施工文档 §4.1）。四臣 + 一君，席位数固定，不做动态增删。"""

    WAR_MINISTER = "WAR_MINISTER"
    FINANCE_MINISTER = "FINANCE_MINISTER"
    FOREIGN_MINISTER = "FOREIGN_MINISTER"
    INTERIOR_MINISTER = "INTERIOR_MINISTER"
    MONARCH = "MONARCH"


class CourtWave(str, Enum):
    """三波朝议（施工文档 §4.1 / §3.3）。"""

    LIMITS = "LIMITS"
    REQUESTS = "REQUESTS"
    RULING = "RULING"


class SeatOutcome(str, Enum):
    """单席调用结局（施工文档 §4.1 / §5.3）。"""

    COMPLETED = "COMPLETED"
    REPAIRED = "REPAIRED"
    SICK = "SICK"
    DEGRADED = "DEGRADED"


class RulingDisposition(str, Enum):
    """君主对某一席的处置（施工文档 §4.1 / §5.5）。"""

    ADOPTED = "ADOPTED"
    PARTIAL = "PARTIAL"
    REJECTED = "REJECTED"
    UNSTATED = "UNSTATED"


class PredictionStatus(str, Enum):
    """预测应验状态（施工文档 §4.1 / §10.2）。"""

    PENDING = "PENDING"
    HIT = "HIT"
    MISS = "MISS"
    INDETERMINATE = "INDETERMINATE"
    # [自行决断 D-06] §11.2 要求换人后「未决预测改为失效状态并保留来源」，
    # 但 §4.1 的四态枚举没有对应成员。复用 INDETERMINATE 会把「人走了所以不算」
    # 和「无法机械判定」混为一谈，使 §16.1 的预测审计不可分辨，故新增终态。
    # 详见 docs/DECISIONS.md D-06。
    VOIDED = "VOIDED"


class ReplacementReason(str, Enum):
    """人事更替原因（施工文档 §4.1 / §11.1）。"""

    LOSS_OF_TRUST = "LOSS_OF_TRUST"
    TENURE_EXPIRED = "TENURE_EXPIRED"
    COUP = "COUP"
    SUCCESSION = "SUCCESSION"


class DeviationKind(str, Enum):
    """阳奉阴违的四种偏移（施工文档 §4.1 / §9.3）。"""

    WAR_OVERCOMMIT = "WAR_OVERCOMMIT"
    FINANCE_UNDERFUND = "FINANCE_UNDERFUND"
    FOREIGN_SOFTEN = "FOREIGN_SOFTEN"
    INTERIOR_UNDERMOBILIZE = "INTERIOR_UNDERMOBILIZE"


# 固定席位顺序（施工文档 §12.1「同急迫度按固定席位顺序」与 §7.4「按 country_id + CourtSeat
# 稳定排序」的唯一排序依据）。顺序取自施工文档 §4.1 枚举的书写顺序。
COURT_SEAT_ORDER: tuple[CourtSeat, ...] = (
    CourtSeat.WAR_MINISTER,
    CourtSeat.FINANCE_MINISTER,
    CourtSeat.FOREIGN_MINISTER,
    CourtSeat.INTERIOR_MINISTER,
    CourtSeat.MONARCH,
)

# 四位大臣（不含君主）。君主逐席裁断字段与旧协议兼容解析共用的取值域。
MINISTER_SEATS: tuple[CourtSeat, ...] = (
    CourtSeat.WAR_MINISTER,
    CourtSeat.FINANCE_MINISTER,
    CourtSeat.FOREIGN_MINISTER,
    CourtSeat.INTERIOR_MINISTER,
)

# 当前朝廷状态结构版本。旧快照缺 courts 字段时按 0 处理（施工文档 §13.4）。
COURT_SCHEMA_VERSION: int = 1


# ---------------------------------------------------------------- §4.2 人格、席位与朝廷
class CourtBelief(_CourtBase):
    """一条本席专属信念（施工文档 §4.2）。``value`` 由场景提供，不由引擎生成。"""

    key: str = Field(min_length=1)
    value: float = Field(ge=0.0, le=1.0)  # 0..1；由场景提供


class SeatPersona(_CourtBase):
    """席位人格（施工文档 §4.2）。

    ``obsession_belief_key`` 必须指向 ``beliefs`` 中的一条——施工文档 §9.2 以「该席执念
    强度高于配置阈值」作为阳奉阴违的触发条件之一，若执念不落在本席信念上，该条件无从取值。
    """

    persona_id: str = Field(min_length=1)
    beliefs: tuple[CourtBelief, CourtBelief]
    temperament_tags: tuple[str, str]
    obsession_belief_key: str = Field(min_length=1)
    obsession_strength: float = Field(ge=0.0, le=1.0)  # 0..1；不直接投影给玩家或其他国家

    @model_validator(mode="after")
    def _obsession_points_at_own_belief(self) -> "SeatPersona":
        keys = [b.key for b in self.beliefs]
        if len(set(keys)) != len(keys):
            raise ValueError(f"persona {self.persona_id!r} has duplicate belief keys: {keys}")
        if self.obsession_belief_key not in keys:
            raise ValueError(
                f"persona {self.persona_id!r} obsession_belief_key "
                f"{self.obsession_belief_key!r} is not one of its beliefs {keys}"
            )
        return self


class CourtPerson(_CourtBase):
    """一位可以就任某一席的人物（施工文档 §4.2）。

    施工文档 §4.3：旧 ``Country.persona`` 保留，并与在任君主的 ``monarch_persona`` 校验。
    因此君主人物必须携带 ``monarch_persona``，四臣人物不得携带——否则镜像校验无从进行。
    """

    person_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    eligible_seat: CourtSeat
    persona: SeatPersona
    monarch_persona: Persona | None = None

    @model_validator(mode="after")
    def _monarch_persona_matches_seat(self) -> "CourtPerson":
        is_monarch = self.eligible_seat is CourtSeat.MONARCH
        if is_monarch and self.monarch_persona is None:
            raise ValueError(
                f"person {self.person_id!r} is eligible for MONARCH but has no monarch_persona"
            )
        if not is_monarch and self.monarch_persona is not None:
            raise ValueError(
                f"person {self.person_id!r} is not a monarch but carries monarch_persona"
            )
        return self


class SeatMemoryEntry(_CourtBase):
    """[契约缺口] 一条本席私有记忆（施工文档 §4.2 引用、§6.1 约定裁剪规则）。

    施工文档未给出字段清单。§6.1 要求按「未决预测优先、最近优先、已过期丢弃」裁剪，
    因此至少需要回合号与关联预测；``kind`` / ``text`` 为记忆正文。字段集待设计确认。
    """

    turn: int = Field(ge=0)
    kind: str = Field(min_length=1)
    text: str = Field(min_length=1)
    related_prediction_id: str | None = None


class SeatPrediction(_CourtBase):
    """一条可机械回读的预测（施工文档 §10.1，字段清单逐条照录）。"""

    prediction_id: str = Field(min_length=1)
    seat: CourtSeat
    created_turn: int = Field(ge=0)
    due_turn: int = Field(ge=0)
    kind: str = Field(min_length=1)
    subject_ids: list[str] = Field(default_factory=list)
    metric: str = Field(min_length=1)
    baseline: float | None = None
    expected_range: tuple[float, float] | None = None
    source_memo_field: str = Field(min_length=1)
    adopted_disposition: RulingDisposition
    status: PredictionStatus = PredictionStatus.PENDING
    evaluated_turn: int | None = Field(default=None, ge=0)
    evidence_event_ids: list[str] = Field(default_factory=list)
    verdict_reason_code: str = ""

    @model_validator(mode="after")
    def _due_after_created(self) -> "SeatPrediction":
        if self.due_turn < self.created_turn:
            raise ValueError("due_turn must be >= created_turn")
        if self.expected_range is not None and self.expected_range[0] > self.expected_range[1]:
            raise ValueError("expected_range must be ordered as (low, high)")
        return self


class TrustReadback(_CourtBase):
    """[契约缺口] 一条信任回读（施工文档 §10.2）。

    §10.2 只规定「至少说明：原预测、结论、证据事件、信任前后值」，且「不得展示内部
    概率阈值或执念真值」。本模型按该四项取最小字段集，未加入任何阈值或执念字段。
    """

    seat: CourtSeat
    turn: int = Field(ge=0)
    prediction_id: str = Field(min_length=1)
    status: PredictionStatus
    evidence_event_ids: list[str] = Field(default_factory=list)
    trust_before: float
    trust_after: float
    summary: str = ""


class ReplacementRecord(_CourtBase):
    """[契约缺口] 一次人事更替的审计记录（施工文档 §11.2 / §12.1）。

    §11.2 要求换人后「未决预测改为失效状态并保留来源」「旧人在任记录写入纪要」，
    §12.1 要求纪要第五段列出更替。字段集按此取最小必要项，待设计确认。
    """

    seat: CourtSeat
    reason: ReplacementReason
    turn: int = Field(ge=0)
    outgoing_person_id: str = Field(min_length=1)
    incoming_person_id: str = Field(min_length=1)
    outgoing_tenure_turns: int = Field(ge=0)
    invalidated_prediction_ids: list[str] = Field(default_factory=list)
    trust_after_reset: float


class CourtSeatState(_CourtBase):
    """一席的运行时状态（施工文档 §4.2，字段清单逐条照录）。"""

    incumbent: CourtPerson
    trust: float
    tenure_turns: int = Field(ge=0)
    private_memories: list[SeatMemoryEntry] = Field(default_factory=list)
    pending_predictions: list[SeatPrediction] = Field(default_factory=list)
    last_readback: TrustReadback | None = None


class CourtState(_CourtBase):
    """一国朝廷（施工文档 §4.2）。

    语义上挂在国家身上，实现上放进 ``WorldState.courts[country_id]``，避免
    ``Country.model_dump()`` 把执念与候补池泄漏给 ``/state``（施工文档 §4.2 末段）。
    """

    country_id: str = Field(min_length=1)
    seats: dict[CourtSeat, CourtSeatState] = Field(default_factory=dict)  # 恰好五席
    candidate_pool: dict[CourtSeat, list[CourtPerson]] = Field(default_factory=dict)
    schema_version: int = Field(default=COURT_SCHEMA_VERSION, ge=0)

    @model_validator(mode="after")
    def _exactly_five_seats(self) -> "CourtState":
        missing = [s.value for s in COURT_SEAT_ORDER if s not in self.seats]
        if missing:
            raise ValueError(
                f"court of {self.country_id!r} is missing seats: {missing}"
            )
        if len(self.seats) != len(COURT_SEAT_ORDER):
            raise ValueError(
                f"court of {self.country_id!r} must hold exactly "
                f"{len(COURT_SEAT_ORDER)} seats, got {len(self.seats)}"
            )
        seen: dict[str, str] = {}
        for seat, state in self.seats.items():
            if state.incumbent.eligible_seat is not seat:
                raise ValueError(
                    f"court of {self.country_id!r} seat {seat.value} holds "
                    f"{state.incumbent.person_id!r}, who is eligible for "
                    f"{state.incumbent.eligible_seat.value}"
                )
            seen[state.incumbent.person_id] = f"seat {seat.value}"
        for seat, pool in self.candidate_pool.items():
            for person in pool:
                if person.eligible_seat is not seat:
                    raise ValueError(
                        f"court of {self.country_id!r} candidate {person.person_id!r} "
                        f"is pooled under {seat.value} but is eligible for "
                        f"{person.eligible_seat.value}"
                    )
                if person.person_id in seen:
                    raise ValueError(
                        f"court of {self.country_id!r} person {person.person_id!r} "
                        f"appears twice ({seen[person.person_id]} and candidate pool "
                        f"of {seat.value})"
                    )
                seen[person.person_id] = f"candidate pool of {seat.value}"
        return self


# ---------------------------------------------------------------- §5.5 君主裁断归一结果
class CourtRuling(_CourtBase):
    """``<DECISION>`` 逐席裁断字段的归一结果（施工文档 §5.5）。

    以 ``dispositions`` 逐席记录 ADOPTED / PARTIAL / REJECTED / UNSTATED。
    新协议直接逐席填写；旧 ``ADOPTED_FROM`` / ``REJECTED`` 两行仍由归一器兼容。
    缺席位不触发旧决策修复，记 ``UNSTATED``。

    ``reason`` 保存官方原始理由；理由超长只截断纪要副本（施工文档 §5.5），
    截断发生在 ``CourtRulingSummary``，不在此处。
    """

    dispositions: dict[CourtSeat, RulingDisposition] = Field(default_factory=dict)
    reason: str = ""
    normalization_warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _covers_four_ministers_only(self) -> "CourtRuling":
        for seat in self.dispositions:
            if seat is CourtSeat.MONARCH:
                raise ValueError("court ruling must not carry a disposition for MONARCH")
        missing = [s.value for s in MINISTER_SEATS if s not in self.dispositions]
        if missing:
            raise ValueError(f"court ruling is missing dispositions for: {missing}")
        return self

    def disposition_of(self, seat: CourtSeat) -> RulingDisposition:
        """返回某一席的处置。

        Args:
            seat: 目标席位。

        Returns:
            该席的 :class:`RulingDisposition`；未记录时按 §5.5 返回 ``UNSTATED``。
        """
        return self.dispositions.get(seat, RulingDisposition.UNSTATED)


# ---------------------------------------------------------------- §4.3 场景种子
class CourtSeed(_CourtBase):
    """一国朝廷的场景种子（施工文档 §4.3 ``Scenario.courts``）。

    完整性校验（五席在任者、每席至少一位候补、错误须指出国家与席位）由
    ``app.scenarios.loader`` 在 ``court_enabled=true`` 时批量执行，
    以便把国家 ID 一并写进错误信息；本模型只约束结构形状。
    """

    seats: dict[CourtSeat, CourtPerson] = Field(default_factory=dict)
    candidate_pool: dict[CourtSeat, list[CourtPerson]] = Field(default_factory=dict)


__all__ = [
    "COURT_SCHEMA_VERSION",
    "COURT_SEAT_ORDER",
    "MINISTER_SEATS",
    "CourtBelief",
    "CourtPerson",
    "CourtRuling",
    "CourtSeat",
    "CourtSeatState",
    "CourtSeed",
    "CourtState",
    "CourtWave",
    "DeviationKind",
    "PredictionStatus",
    "ReplacementReason",
    "ReplacementRecord",
    "RulingDisposition",
    "SeatMemoryEntry",
    "SeatOutcome",
    "SeatPersona",
    "SeatPrediction",
    "TrustReadback",
]
