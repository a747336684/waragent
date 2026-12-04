"""结构化预测的生成与机械应验判定（施工文档 §10.1 / §10.2）。

本模块只做两件事：

1. 从四臣奏报里**机械地**抽出可回读的结构化预测（§10.1 的字段清单逐条落位）；
2. 用本回合已经完整的世界状态与领域事件，判定 HIT / MISS / INDETERMINATE。

硬约束：

- 本模块**绝不**触碰信任。升降属 :mod:`app.engine.trust_policy`（§10.2 末段）。
- 自由文本主张（``RISK_IF_IGNORED`` / ``REPUTATION_COST``）一律 ``INDETERMINATE``；
  §10.2 明令禁止用关键词猜自由文本是否应验。
- 无法机械判定就记 ``INDETERMINATE``，不升不降。
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from enum import Enum
from typing import Mapping, Optional, Sequence

from app.domain.constants import CourtConstants
from app.domain.court import (
    MINISTER_SEATS,
    CourtRuling,
    CourtSeat,
    PredictionStatus,
    RulingDisposition,
    SeatPrediction,
)
from app.domain.court_memos import (
    CourtMemo,
    DeficitVerdict,
    FinanceMemo,
    ForeignMemo,
    InteriorMemo,
    WarMemo,
)
from app.domain.events import DomainEvent
from app.domain.world import WorldState

log = logging.getLogger("waragent.court")

PREDICTION_ID_SALT: str = "court-prediction-v1"
"""预测 ID 的盐。§2.7 禁用内置 ``hash()``，一律 sha256。"""

RANGE_OPEN_LOW: float = -1e18
RANGE_OPEN_HIGH: float = 1e18
"""开放端哨兵值。

``SeatPrediction.expected_range`` 是 ``tuple[float, float]``，表达不了单边开区间；
``math.inf`` 又会被 pydantic 的 JSON 序列化写成 ``null``，快照回读时直接炸。
因此用两个远超任何游戏量纲的哨兵值表示「这一端不设限」。
**它们不是平衡数值**，改动它们不会改变任何结算结果。
"""


class PredictionKind(str, Enum):
    """预测的机械类型（实现层枚举，C-04：不属 §4.1 契约枚举）。

    ``SeatPrediction.kind`` 的类型是 ``str``，这里用枚举只为了让取值集可枚举、
    可断言，不改变契约字段类型。
    """

    WAR_ACTION_EXECUTED = "WAR_ACTION_EXECUTED"
    FINANCE_TREASURY_BAND = "FINANCE_TREASURY_BAND"
    FINANCE_DEFICIT_VERDICT = "FINANCE_DEFICIT_VERDICT"
    FOREIGN_TOP_THREAT_HOSTILE = "FOREIGN_TOP_THREAT_HOSTILE"
    INTERIOR_STABILITY_BAND = "INTERIOR_STABILITY_BAND"
    INTERIOR_GOVERNMENT_STATUS = "INTERIOR_GOVERNMENT_STATUS"
    FREE_TEXT_CLAIM = "FREE_TEXT_CLAIM"


MACHINE_CHECKABLE_KINDS: frozenset[str] = frozenset(
    k.value for k in PredictionKind if k is not PredictionKind.FREE_TEXT_CLAIM
)
"""可机械判定的类型集合。不在集合内的一律 ``INDETERMINATE``。"""


class VerdictReason(str, Enum):
    """判定理由码，写入 ``SeatPrediction.verdict_reason_code``。

    理由码只陈述「根据什么得出结论」，不携带任何阈值与概率（§10.2）。
    """

    EXECUTED = "EXECUTED"
    NOT_EXECUTED = "NOT_EXECUTED"
    IN_BAND = "IN_BAND"
    OUT_OF_BAND = "OUT_OF_BAND"
    VERDICT_MATCHED = "VERDICT_MATCHED"
    VERDICT_MISMATCHED = "VERDICT_MISMATCHED"
    HOSTILE_ACT_OBSERVED = "HOSTILE_ACT_OBSERVED"
    WINDOW_CLOSED_NO_HOSTILITY = "WINDOW_CLOSED_NO_HOSTILITY"
    FREE_TEXT_NOT_MACHINE_CHECKABLE = "FREE_TEXT_NOT_MACHINE_CHECKABLE"
    REJECTED_BY_MONARCH = "REJECTED_BY_MONARCH"
    PARTIALLY_ADOPTED_BY_MONARCH = "PARTIALLY_ADOPTED_BY_MONARCH"
    SUBJECT_UNKNOWN = "SUBJECT_UNKNOWN"
    COUNTRY_INACTIVE = "COUNTRY_INACTIVE"
    OVERDUE_NO_EVIDENCE = "OVERDUE_NO_EVIDENCE"
    NOT_DUE = "NOT_DUE"


@dataclass(frozen=True)
class PredictionVerdict:
    """一条预测的判定结果（只读，不含任何信任数值）。

    Attributes:
        prediction_id: 被判定的预测 ID。
        seat: 归属席位。
        status: ``HIT`` / ``MISS`` / ``INDETERMINATE`` / ``PENDING``（未到期仍待决）。
        evidence_event_ids: 支撑结论的领域事件 ID，按事件顺序去重。
        reason_code: :class:`VerdictReason` 的取值。
        evaluated_turn: 作出判定的回合。
    """

    prediction_id: str
    seat: CourtSeat
    status: PredictionStatus
    evidence_event_ids: tuple[str, ...]
    reason_code: str
    evaluated_turn: int

    @property
    def resolved(self) -> bool:
        """是否已结案（非 ``PENDING``）。"""
        return self.status is not PredictionStatus.PENDING


def prediction_id_for(
    *, random_seed: int, turn: int, country_id: str, seat: CourtSeat, index: int
) -> str:
    """生成确定性预测 ID。

    Args:
        random_seed: 世界随机种子（``simulation.random_seed``）。
        turn: 预测创建回合。
        country_id: 国家 ID。
        seat: 席位。
        index: 同一（回合，国家）内的递增序号，保证同席多条预测不撞号。

    Returns:
        ``pr_`` 前缀的 16 位十六进制字符串。同输入恒同输出（§2.7）。

    Raises:
        ValueError: ``country_id`` 为空串。
    """
    if not country_id:
        raise ValueError("country_id must not be empty")
    raw = "|".join(
        [
            PREDICTION_ID_SALT,
            str(int(random_seed)),
            str(int(turn)),
            country_id,
            seat.value,
            str(int(index)),
        ]
    )
    return "pr_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _disposition_for(ruling: Optional[CourtRuling], seat: CourtSeat) -> RulingDisposition:
    """取某一席的君主处置；无裁断时按 §5.5 记 ``UNSTATED``。"""
    if ruling is None:
        return RulingDisposition.UNSTATED
    return ruling.disposition_of(seat)


class _IdGen:
    """一国一回合内的预测 ID 发号器（内部工具，不对外暴露）。"""

    def __init__(self, *, random_seed: int, turn: int, country_id: str) -> None:
        self._seed = random_seed
        self._turn = turn
        self._country_id = country_id
        self._n = 0

    def next_for(self, seat: CourtSeat) -> str:
        pid = prediction_id_for(
            random_seed=self._seed,
            turn=self._turn,
            country_id=self._country_id,
            seat=seat,
            index=self._n,
        )
        self._n += 1
        return pid


def _free_text_claim(
    *,
    ids: _IdGen,
    seat: CourtSeat,
    turn: int,
    due_turn: int,
    field_name: str,
    disposition: RulingDisposition,
) -> SeatPrediction:
    """构造一条自由文本主张。

    它被记录下来只为了进纪要与审计；:class:`PredictionEvaluator` 对它恒判
    ``INDETERMINATE``，永不影响信任（§10.2 禁令）。
    """
    return SeatPrediction(
        prediction_id=ids.next_for(seat),
        seat=seat,
        created_turn=turn,
        due_turn=due_turn,
        kind=PredictionKind.FREE_TEXT_CLAIM.value,
        subject_ids=[],
        metric="free_text",
        baseline=None,
        expected_range=None,
        source_memo_field=field_name,
        adopted_disposition=disposition,
    )


def _war_predictions(
    memo: WarMemo, *, ids: _IdGen, turn: int, disposition: RulingDisposition
) -> list[SeatPrediction]:
    """军务：采纳的动作 + 目标是否执行（§10.2 第一条）。"""
    out: list[SeatPrediction] = []
    for i, prop in enumerate(memo.proposals):
        action = (prop.action or "").strip().upper()
        if not action or action == "NONE":
            continue
        out.append(
            SeatPrediction(
                prediction_id=ids.next_for(memo.seat),
                seat=memo.seat,
                created_turn=turn,
                due_turn=turn,
                kind=PredictionKind.WAR_ACTION_EXECUTED.value,
                subject_ids=[prop.target] if prop.target else [],
                metric=f"action:{action}",
                baseline=float(prop.commitment) if prop.commitment is not None else None,
                expected_range=None,
                source_memo_field=f"PROPOSED_ACTION_{i + 1}",
                adopted_disposition=disposition,
            )
        )
    return out


def _finance_predictions(
    memo: FinanceMemo,
    *,
    ids: _IdGen,
    turn: int,
    treasury_now: int,
    tolerance: float,
    horizon: int,
    disposition: RulingDisposition,
) -> list[SeatPrediction]:
    """财政：到期国库是否进入赤字裁断对应的区间（§10.2 第二条）。

    三个裁断映射到三段**不重叠**的国库区间（以回合初国库为基准）：

    - ``SOLVENT``：不跌破 ``baseline * (1 - tolerance)``；
    - ``STRAINED``：跌到 ``[baseline * tolerance, baseline * (1 - tolerance))``；
    - ``CRISIS``：跌破 ``baseline * tolerance``。

    ``deficit_forecast_turns`` 给了地平线就用它，没给就用观察窗口。
    """
    base = float(treasury_now)
    low_edge = base * (1.0 - tolerance)
    floor_edge = base * tolerance
    if memo.deficit_verdict is DeficitVerdict.SOLVENT:
        band = (low_edge, RANGE_OPEN_HIGH)
    elif memo.deficit_verdict is DeficitVerdict.STRAINED:
        band = (floor_edge, low_edge)
    else:
        band = (RANGE_OPEN_LOW, floor_edge)
    if band[0] > band[1]:
        band = (band[1], band[1])
    due = turn + (
        memo.deficit_forecast_turns
        if memo.deficit_forecast_turns is not None
        else horizon
    )
    return [
        SeatPrediction(
            prediction_id=ids.next_for(memo.seat),
            seat=memo.seat,
            created_turn=turn,
            due_turn=due,
            kind=PredictionKind.FINANCE_DEFICIT_VERDICT.value,
            subject_ids=[],
            metric=f"treasury:{memo.deficit_verdict.value}",
            baseline=base,
            expected_range=band,
            source_memo_field="DEFICIT_FORECAST",
            adopted_disposition=disposition,
        )
    ]


def _foreign_predictions(
    memo: ForeignMemo,
    *,
    ids: _IdGen,
    turn: int,
    window: int,
    disposition: RulingDisposition,
) -> list[SeatPrediction]:
    """外务：威胁排序首位是否在观察窗口内对本国敌对（§10.2 第三条）。"""
    if not memo.threat_ranking:
        return []
    top = memo.threat_ranking[0]
    return [
        SeatPrediction(
            prediction_id=ids.next_for(memo.seat),
            seat=memo.seat,
            created_turn=turn,
            due_turn=turn + window,
            kind=PredictionKind.FOREIGN_TOP_THREAT_HOSTILE.value,
            subject_ids=[top],
            metric="top_threat_hostility",
            baseline=None,
            expected_range=None,
            source_memo_field="THREAT_RANKING",
            adopted_disposition=disposition,
        )
    ]


def _interior_predictions(
    memo: InteriorMemo,
    *,
    ids: _IdGen,
    turn: int,
    stability_now: float,
    tolerance: float,
    horizon: int,
    disposition: RulingDisposition,
) -> list[SeatPrediction]:
    """内政：动员导致的稳定变化与政府状态倒计时（§10.2 第四条）。"""
    base = float(stability_now)
    target = base - float(memo.mobilization_stability_cost)
    out = [
        SeatPrediction(
            prediction_id=ids.next_for(memo.seat),
            seat=memo.seat,
            created_turn=turn,
            due_turn=turn,
            kind=PredictionKind.INTERIOR_STABILITY_BAND.value,
            subject_ids=[],
            metric="stability",
            baseline=base,
            expected_range=(target - tolerance, target + tolerance),
            source_memo_field="MOBILIZATION_STABILITY_COST",
            adopted_disposition=disposition,
        )
    ]
    due = turn + (
        memo.stability_forecast_turns
        if memo.stability_forecast_turns is not None
        else horizon
    )
    out.append(
        SeatPrediction(
            prediction_id=ids.next_for(memo.seat),
            seat=memo.seat,
            created_turn=turn,
            due_turn=due,
            kind=PredictionKind.INTERIOR_GOVERNMENT_STATUS.value,
            subject_ids=[],
            metric=f"government_status:{memo.stability_verdict.value}",
            baseline=base,
            expected_range=None,
            source_memo_field="STABILITY_FORECAST",
            adopted_disposition=disposition,
        )
    )
    return out


def build_predictions(
    *,
    memos: Mapping[CourtSeat, Optional[CourtMemo]],
    ruling: Optional[CourtRuling],
    world: WorldState,
    country_id: str,
    turn: int,
    constants: Optional[CourtConstants] = None,
) -> list[SeatPrediction]:
    """从四臣奏报抽出本回合的结构化预测（施工文档 §10.1）。

    只从**已分型成功**的奏报抽取；称病席位不产生任何预测（§2.5 失败不造假）。

    Args:
        memos: 席位 -> 奏报（称病时为 ``None``）。只读四位大臣，君主不产生预测。
        ruling: 君主裁断；``None`` 时所有席位记 ``UNSTATED``。
        world: 回合初的世界状态，用于取基准值（国库、稳定）。
        country_id: 国家 ID，必须存在于 ``world.countries``。
        turn: 当前回合号。
        constants: 朝廷常量；为 ``None`` 时退回 ``world.court_constants``。

    Returns:
        本回合新建的 :class:`SeatPrediction` 列表，按固定席位顺序排列。

    Raises:
        ValueError: ``country_id`` 不在世界中，或未提供任何朝廷常量。
    """
    country = world.countries.get(country_id)
    if country is None:
        raise ValueError(f"world has no country {country_id!r}")
    cc = constants if constants is not None else world.court_constants
    if cc is None:
        raise ValueError(
            "court constants are required to build predictions; "
            "pass constants= or set world.court_constants"
        )
    tolerance = float(cc.prediction.tolerance)
    window = int(cc.prediction.observation_window_turns)
    ids = _IdGen(
        random_seed=int(world.simulation.random_seed),
        turn=int(turn),
        country_id=country_id,
    )
    out: list[SeatPrediction] = []
    for seat in MINISTER_SEATS:
        memo = memos.get(seat)
        if memo is None:
            continue
        disposition = _disposition_for(ruling, seat)
        if isinstance(memo, WarMemo):
            out.extend(_war_predictions(memo, ids=ids, turn=turn, disposition=disposition))
        elif isinstance(memo, FinanceMemo):
            out.extend(
                _finance_predictions(
                    memo,
                    ids=ids,
                    turn=turn,
                    treasury_now=int(country.treasury),
                    tolerance=tolerance,
                    horizon=window,
                    disposition=disposition,
                )
            )
        elif isinstance(memo, ForeignMemo):
            out.extend(
                _foreign_predictions(
                    memo, ids=ids, turn=turn, window=window, disposition=disposition
                )
            )
        elif isinstance(memo, InteriorMemo):
            out.extend(
                _interior_predictions(
                    memo,
                    ids=ids,
                    turn=turn,
                    stability_now=float(country.stability),
                    tolerance=tolerance,
                    horizon=window,
                    disposition=disposition,
                )
            )
        else:  # pragma: no cover - 判别联合已穷举，此处只为不静默吞掉未知型别
            raise ValueError(f"unknown memo type for seat {seat.value}: {type(memo)!r}")
        risk_text = (getattr(memo, "risk_if_ignored", "") or "").strip()
        if risk_text:
            out.append(
                _free_text_claim(
                    ids=ids,
                    seat=seat,
                    turn=turn,
                    due_turn=turn + window,
                    field_name="RISK_IF_IGNORED",
                    disposition=disposition,
                )
            )
        rep_text = (getattr(memo, "reputation_cost", "") or "").strip()
        if rep_text:
            out.append(
                _free_text_claim(
                    ids=ids,
                    seat=seat,
                    turn=turn,
                    due_turn=turn + window,
                    field_name="REPUTATION_COST",
                    disposition=disposition,
                )
            )
    return out


HOSTILE_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "war.declared",
        "war.battle_resolved",
        "war.region_control_changed",
        "war.region_control_transferred",
        "diplomacy.treaty_broken",
        "military.supply_raided",
    }
)
"""判定「对本国敌对」的结构化事件类型（§10.2 第三条）。

只收宣战、交火、领土转移、毁约、断补给这五类**动作**事件；
外交提议被拒不算敌对行为，否则一次普通拒绝就能把外务的威胁排序“猫对”。

``military.supply_line_cut`` 刻意不在此列：该事件只记录断补的受害国与格子，
没有足以机械归因到某个敌国的攻击者。按施工文档 §10.2，无法机械证明时宁可
不判，不能把它猜成某一国的敌对行为。
"""

FISCAL_CRISIS_EVENT_TYPE: str = "economy.fiscal_crisis"


def _event_touches(ev: DomainEvent, actor: str, victim: str) -> bool:
    """事件是否描述了 ``actor`` 对 ``victim`` 的一次行为。"""
    actors = set(ev.actor_country_ids or ())
    subjects = set(ev.subject_ids or ())
    ni = ev.numeric_impact or {}
    for key in ("attackers", "parties", "aggressor", "raider"):
        val = ni.get(key)
        if isinstance(val, str):
            actors.add(val)
        elif isinstance(val, (list, tuple)):
            actors.update(str(v) for v in val)
    for key in (
        "defenders", "target", "victim", "parties", "victim_country_id",
        "old_controller", "previous_controller",
    ):
        val = ni.get(key)
        if isinstance(val, str):
            subjects.add(val)
        elif isinstance(val, (list, tuple)):
            subjects.update(str(v) for v in val)
    if actor == victim or actor not in actors:
        return False
    return victim in subjects


def _command_executes(command: object, action: str, target: Optional[str]) -> bool:
    """官方命令里是否真的包含该动作（必要时连目标一起比）。

    ``command`` 故意写成 ``object``：本模块不得反向依赖命令层的具体类型，
    只需要它有 ``military`` 序列（模块边界，施工文档 §2.1）。
    """
    military = getattr(command, "military", None) or ()
    for mc in military:
        mc_action = getattr(getattr(mc, "action", None), "value", None)
        if mc_action != action:
            continue
        if target is None:
            return True
        if getattr(mc, "target_id", None) == target:
            return True
    return False


class PredictionEvaluator:
    """三态应验判定器（施工文档 §10.2）。

    **本类不修改任何状态**：既不改信任，也不回写 ``SeatPrediction``。
    它只返回 :class:`PredictionVerdict` 列表，由 :mod:`app.engine.trust_policy`
    集中落地（§2.8：状态变更集中在契约定义的位置）。
    """

    def __init__(self, constants: Optional[CourtConstants] = None) -> None:
        """
        Args:
            constants: 朝廷常量；为 ``None`` 时每次调用退回 ``world.court_constants``。
        """
        self._constants = constants

    def _resolve_constants(self, world: WorldState) -> CourtConstants:
        cc = self._constants if self._constants is not None else world.court_constants
        if cc is None:
            raise ValueError(
                "court constants are required to evaluate predictions; "
                "pass constants= or set world.court_constants"
            )
        return cc

    def evaluate(
        self,
        *,
        predictions: Sequence[SeatPrediction],
        world: WorldState,
        country_id: str,
        turn: int,
        events: Sequence[DomainEvent] = (),
        effective_command: object = None,
    ) -> list[PredictionVerdict]:
        """对一国的待决预测逐条判定。

        Args:
            predictions: 待判定的预测（通常是四席的 ``pending_predictions`` 汇总）。
            world: **本回合结算完毕后**的世界状态（§10.3：AFTERMATH 之后）。
            country_id: 预测所属国家。
            turn: 当前回合号。
            events: 本回合已生成的领域事件；跨回合证据靠逐回合累积，不需要重读历史。
            effective_command: 本回合真正执行的命令（§9.4 的实际命令）；
                为 ``None`` 时军务与内政的执行类预测无法机械判定。

        Returns:
            与 ``predictions`` 同序的判定列表；未到期者返回 ``PENDING``。

        Raises:
            ValueError: 未提供朝廷常量，或 ``country_id`` 不在世界中。
        """
        country = world.countries.get(country_id)
        if country is None:
            raise ValueError(f"world has no country {country_id!r}")
        cc = self._resolve_constants(world)
        overdue = int(cc.prediction.overdue_turns)
        turn_events = [e for e in events if int(e.turn) == int(turn)]
        out: list[PredictionVerdict] = []
        for pred in predictions:
            out.append(
                self._evaluate_one(
                    pred,
                    world=world,
                    country=country,
                    country_id=country_id,
                    turn=turn,
                    events=turn_events,
                    effective_command=effective_command,
                    overdue_turns=overdue,
                )
            )
        return out

    # ------------------------------------------------------------------ 逐条判定
    def _evaluate_one(
        self,
        pred: SeatPrediction,
        *,
        world: WorldState,
        country: object,
        country_id: str,
        turn: int,
        events: Sequence[DomainEvent],
        effective_command: object,
        overdue_turns: int,
    ) -> PredictionVerdict:
        """单条预测的判定入口。任何无法机械证明的情形都落到 ``INDETERMINATE``。"""

        def verdict(
            status: PredictionStatus,
            reason: VerdictReason,
            evidence: Sequence[str] = (),
        ) -> PredictionVerdict:
            seen: list[str] = []
            for eid in evidence:
                if eid and eid not in seen:
                    seen.append(eid)
            return PredictionVerdict(
                prediction_id=pred.prediction_id,
                seat=pred.seat,
                status=status,
                evidence_event_ids=tuple(seen),
                reason_code=reason.value,
                evaluated_turn=int(turn),
            )

        if pred.status is not PredictionStatus.PENDING:
            return verdict(pred.status, VerdictReason.NOT_DUE, pred.evidence_event_ids)

        # 逐席只有一个 PARTIAL 状态，无法可靠判断该席的哪条预测被完整采用。
        # 保守结案为无法判定，避免把君主改写后的结果计入该席信任升降。
        if pred.adopted_disposition is RulingDisposition.PARTIAL:
            return verdict(
                PredictionStatus.INDETERMINATE,
                VerdictReason.PARTIALLY_ADOPTED_BY_MONARCH,
            )

        # 自由文本：永远不升不降（§10.2 加粗禁令）。不等到期，当场结案。
        if pred.kind == PredictionKind.FREE_TEXT_CLAIM.value:
            return verdict(
                PredictionStatus.INDETERMINATE,
                VerdictReason.FREE_TEXT_NOT_MACHINE_CHECKABLE,
            )

        if pred.kind not in MACHINE_CHECKABLE_KINDS:
            log.warning(
                "prediction %s carries unknown kind %r; recorded as INDETERMINATE",
                pred.prediction_id,
                pred.kind,
            )
            return verdict(
                PredictionStatus.INDETERMINATE,
                VerdictReason.FREE_TEXT_NOT_MACHINE_CHECKABLE,
            )

        if getattr(country, "eliminated", False):
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.COUNTRY_INACTIVE)

        if pred.kind == PredictionKind.WAR_ACTION_EXECUTED.value:
            return self._judge_war(pred, turn=turn, events=events,
                                   effective_command=effective_command, verdict=verdict)
        if pred.kind == PredictionKind.INTERIOR_STABILITY_BAND.value:
            return self._judge_stability(pred, country=country,
                                         effective_command=effective_command, verdict=verdict)
        if pred.kind in (
            PredictionKind.FINANCE_TREASURY_BAND.value,
            PredictionKind.FINANCE_DEFICIT_VERDICT.value,
        ):
            return self._judge_finance(pred, country=country, country_id=country_id,
                                       turn=turn, events=events, verdict=verdict)
        if pred.kind == PredictionKind.FOREIGN_TOP_THREAT_HOSTILE.value:
            return self._judge_foreign(pred, country_id=country_id, turn=turn,
                                       events=events, verdict=verdict)
        if pred.kind == PredictionKind.INTERIOR_GOVERNMENT_STATUS.value:
            return self._judge_government(pred, country=country, turn=turn, verdict=verdict)

        # 到不了：上面已穷举 MACHINE_CHECKABLE_KINDS。保留分支以免新增类型时静默通过。
        if int(turn) > int(pred.due_turn) + overdue_turns:
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.OVERDUE_NO_EVIDENCE)
        return verdict(PredictionStatus.PENDING, VerdictReason.NOT_DUE)

    # ------------------------------------------------------------------ 军务
    @staticmethod
    def _judge_war(pred, *, turn, events, effective_command, verdict):
        """采纳的动作 + 目标是否执行（§10.2 第一条）。

        被君主驳回的建议天然不会被执行，拿它扣军务的信任是冤案；
        因此 ``REJECTED`` 一律 ``INDETERMINATE``，不升不降。
        """
        if pred.adopted_disposition is RulingDisposition.REJECTED:
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.REJECTED_BY_MONARCH)
        if effective_command is None:
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.SUBJECT_UNKNOWN)
        action = pred.metric.split(":", 1)[1] if ":" in pred.metric else pred.metric
        target = pred.subject_ids[0] if pred.subject_ids else None
        battles = [
            e.id
            for e in events
            if e.type == "war.battle_resolved" and int(e.turn) == int(turn)
        ]
        if _command_executes(effective_command, action, target):
            return verdict(PredictionStatus.HIT, VerdictReason.EXECUTED, battles)
        return verdict(PredictionStatus.MISS, VerdictReason.NOT_EXECUTED, battles)

    # ------------------------------------------------------------------ 内政稳定
    @staticmethod
    def _judge_stability(pred, *, country, effective_command, verdict):
        """动员导致的稳定变化是否落入预测区间（§10.2 第四条）。

        本回合根本没动员时，「动员的稳定代价」无从验证，记 ``INDETERMINATE``。
        """
        if effective_command is None:
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.SUBJECT_UNKNOWN)
        if not _command_executes(effective_command, "MOBILIZE", None):
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.NOT_EXECUTED)
        if pred.expected_range is None:
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.SUBJECT_UNKNOWN)
        low, high = pred.expected_range
        actual = float(getattr(country, "stability", 0.0))
        if low <= actual <= high:
            return verdict(PredictionStatus.HIT, VerdictReason.IN_BAND)
        return verdict(PredictionStatus.MISS, VerdictReason.OUT_OF_BAND)

    # ------------------------------------------------------------------ 财政
    @staticmethod
    def _judge_finance(pred, *, country, country_id, turn, events, verdict):
        """到期国库是否进入预测区间，以及是否出现结构化赤字事件（§10.2 第二条）。"""
        crisis = [
            e.id
            for e in events
            if e.type == FISCAL_CRISIS_EVENT_TYPE
            and country_id in set(e.actor_country_ids or ())
        ]
        expected_verdict = pred.metric.split(":", 1)[1] if ":" in pred.metric else ""
        # 财政说「安全」却当场爆了财政危机：不用等到期，当回合就算没说准。
        if crisis and expected_verdict == DeficitVerdict.SOLVENT.value:
            return verdict(PredictionStatus.MISS, VerdictReason.VERDICT_MISMATCHED, crisis)
        if int(turn) < int(pred.due_turn):
            return verdict(PredictionStatus.PENDING, VerdictReason.NOT_DUE, crisis)
        if pred.expected_range is None:
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.SUBJECT_UNKNOWN, crisis)
        low, high = pred.expected_range
        actual = float(getattr(country, "treasury", 0))
        if low <= actual <= high:
            return verdict(PredictionStatus.HIT, VerdictReason.IN_BAND, crisis)
        return verdict(PredictionStatus.MISS, VerdictReason.OUT_OF_BAND, crisis)


    # ------------------------------------------------------------------ 外务
    @staticmethod
    def _judge_foreign(pred, *, country_id, turn, events, verdict):
        """首位威胁是否在观察窗口内对本国采取敌对行动（§10.2 第三条）。

        只使用 :data:`HOSTILE_EVENT_TYPES` 中可归因的结构化领域事件。事件一旦
        出现立即命中；直到 ``due_turn`` 仍无事件才落空。跨回合证据由
        ``TrustPolicy._carry_evidence`` 保留，这里合并已有证据以便旧快照或
        中断后重放仍可得到同一审计记录。
        """
        threat = pred.subject_ids[0] if pred.subject_ids else ""
        if not threat:
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.SUBJECT_UNKNOWN)

        evidence: list[str] = list(pred.evidence_event_ids)
        for event in events:
            if event.type not in HOSTILE_EVENT_TYPES:
                continue
            if not _event_touches(event, threat, country_id):
                continue
            if event.id and event.id not in evidence:
                evidence.append(event.id)

        if evidence:
            return verdict(
                PredictionStatus.HIT,
                VerdictReason.HOSTILE_ACT_OBSERVED,
                evidence,
            )
        if int(turn) < int(pred.due_turn):
            return verdict(PredictionStatus.PENDING, VerdictReason.NOT_DUE)
        return verdict(PredictionStatus.MISS, VerdictReason.WINDOW_CLOSED_NO_HOSTILITY)

    # ------------------------------------------------------------------ 内政政府状态
    @staticmethod
    def _judge_government(pred, *, country, turn, verdict):
        """到期后的政府状态是否与内政大臣的档位预报一致（§10.2 第四条）。"""
        expected = pred.metric.split(":", 1)[1] if ":" in pred.metric else ""
        actual_status = getattr(country, "government_status", None)
        actual = getattr(actual_status, "value", actual_status)
        if not expected or actual is None:
            return verdict(PredictionStatus.INDETERMINATE, VerdictReason.SUBJECT_UNKNOWN)
        if int(turn) < int(pred.due_turn):
            return verdict(PredictionStatus.PENDING, VerdictReason.NOT_DUE)
        if str(actual) == expected:
            return verdict(PredictionStatus.HIT, VerdictReason.VERDICT_MATCHED)
        return verdict(PredictionStatus.MISS, VerdictReason.VERDICT_MISMATCHED)
