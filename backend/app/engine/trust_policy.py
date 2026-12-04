"""信任升降与席位回读（施工文档 §10.2 末段 / §10.3）。

本模块是 **席位运行时状态的唯一写入口**（§2.8：状态变更集中在契约定义的位置）：

- ``CourtSeatState.trust``
- ``CourtSeatState.pending_predictions``
- ``CourtSeatState.last_readback``

:mod:`app.engine.prediction_evaluator` 只出判定，不碰状态；人事更替则由
:mod:`app.engine.personnel` 调用本模块暴露的 :func:`void_pending_predictions` 完成失效。

§2.8 不变量（无新隐藏乘数）：信任**只**影响下一回合的输入元数据与换人，
不直接改战斗力、税收、稳定与信誉。本模块因此不得 import 任何结算引擎。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from app.domain.constants import CourtConstants
from app.domain.court import (
    COURT_SEAT_ORDER,
    CourtSeat,
    CourtSeatState,
    CourtState,
    PredictionStatus,
    SeatPrediction,
    TrustReadback,
)
from app.engine.prediction_evaluator import PredictionVerdict

log = logging.getLogger("waragent.court")

READBACK_SUMMARY_MAX_CHARS: int = 160
"""回读摘要的硬上限。超长截断，不让它撑爆下回合的席位提示预算（§6.1）。"""


@dataclass(frozen=True)
class SeatTrustChange:
    """一席本回合的信任变动汇总。

    Attributes:
        seat: 席位。
        trust_before: 本回合应用任何变动**之前**的信任。
        trust_after: 夹到上下界后的最终信任。
        hits: 本回合结案为 ``HIT`` 的预测数。
        misses: 本回合结案为 ``MISS`` 的预测数。
        indeterminate: 本回合结案为 ``INDETERMINATE`` 的预测数（不升不降）。
        forgetting_delta: 遗忘带来的位移（向初值回归）。
    """

    seat: CourtSeat
    trust_before: float
    trust_after: float
    hits: int
    misses: int
    indeterminate: int
    forgetting_delta: float


@dataclass(frozen=True)
class TrustApplication:
    """一国一回合的信任结算结果。

    Attributes:
        country_id: 国家 ID。
        turn: 回合号。
        changes: 按固定席位顺序的信任变动。
        readbacks: 本回合产生的全部回读（只对已结案的预测）。
        resolved: 已结案并从 ``pending_predictions`` 移出的预测副本。
    """

    country_id: str
    turn: int
    changes: tuple[SeatTrustChange, ...]
    readbacks: tuple[TrustReadback, ...]
    resolved: tuple[SeatPrediction, ...]

    def change_for(self, seat: CourtSeat) -> Optional[SeatTrustChange]:
        """取某一席的变动；无此席时返回 ``None``。"""
        for c in self.changes:
            if c.seat is seat:
                return c
        return None

    def readbacks_for(self, seat: CourtSeat) -> tuple[TrustReadback, ...]:
        """取某一席的回读，保持原顺序。"""
        return tuple(r for r in self.readbacks if r.seat is seat)


def _summarize(
    pred: SeatPrediction,
    verdict: PredictionVerdict,
    trust_before: float,
    trust_after: float,
) -> str:
    """拼一句回读摘要。

    §10.2 硬要求：回读至少说明原预测、结论、证据事件、信任前后值；
    **不得展示内部概率阈值或执念真值**。因此这里只拼接预测字段与判定码，
    绝不读 ``CourtConstants.insubordination`` 或 ``SeatPersona.obsession_strength``。
    """
    delta = trust_after - trust_before
    if delta > 0:
        arrow = "\u2191"
    elif delta < 0:
        arrow = "\u2193"
    else:
        arrow = "\u2192"
    text = (
        f"\u7b2c{pred.created_turn}\u56de\u5408\u300c{pred.source_memo_field}\u300d"
        f"\u9884\u6d4b {pred.metric}\uff1a{verdict.status.value}"
        f"\uff08{verdict.reason_code}\uff0c\u8bc1\u636e {len(verdict.evidence_event_ids)} \u6761\uff09"
        f"\uff1b\u4fe1\u4efb {trust_before:.3f} {arrow} {trust_after:.3f}"
    )
    if len(text) > READBACK_SUMMARY_MAX_CHARS:
        text = text[: READBACK_SUMMARY_MAX_CHARS - 1] + "\u2026"
    return text


class TrustPolicy:
    """根据判定结果升降信任并产出回读（§10.2）。

    每回合对每席的顺序固定为：

    1. **先遗忘**：信任按 ``forgetting_rate`` 向 ``initial`` 回归一步；
    2. **再升降**：每条结案预测依次 ``+hit_increment`` / ``-miss_decrement``；
    3. **每一步都夹**到 ``[minimum, maximum]``。

    先遗忘后升降是有意为之：否则本回合刚挣到的分会被同一回合的遗忘抹掉一部分，
    玩家会看到「猫对了但信任只涨了一半」这种不可解释的数字。
    """

    def __init__(self, constants: CourtConstants) -> None:
        """
        Args:
            constants: 朝廷常量；信任相关数值全部取自 ``constants.trust``。

        Raises:
            ValueError: ``constants`` 为 ``None``。
        """
        if constants is None:
            raise ValueError("TrustPolicy requires CourtConstants")
        self._constants = constants

    @property
    def constants(self) -> CourtConstants:
        """只读暴露本策略持有的常量。"""
        return self._constants

    def clamp(self, trust: float) -> float:
        """把信任夹到配置的上下界。"""
        t = self._constants.trust
        return max(float(t.minimum), min(float(t.maximum), float(trust)))

    def band_index(self, trust: float) -> int:
        """信任落在第几个档（``0`` 为最低档）。

        Args:
            trust: 信任值。

        Returns:
            档位下标，范围 ``[0, len(band_edges)]``。
        """
        edges = list(self._constants.trust.band_edges)
        idx = 0
        for edge in edges:
            if float(trust) >= float(edge):
                idx += 1
        return idx

    def is_derelict(self, trust: float) -> bool:
        """信任是否已低于失职底线（§11.1）。"""
        return float(trust) < float(self._constants.trust.dereliction_threshold)

    # ------------------------------------------------------------------ 主流程
    def apply(
        self,
        *,
        court_state: CourtState,
        verdicts: Sequence[PredictionVerdict],
        turn: int,
        country_id: Optional[str] = None,
    ) -> TrustApplication:
        """应用一国本回合的全部判定，就地更新席位状态并产出回读。

        Args:
            court_state: 本国朝廷状态；**会被就地修改**（trust / pending_predictions /
                last_readback 三项）。
            verdicts: :class:`PredictionEvaluator` 本回合的输出。
            turn: 当前回合号。
            country_id: 国家 ID；缺省取 ``court_state.country_id``。

        Returns:
            :class:`TrustApplication`，含逐席变动、回读与已结案预测。

        Raises:
            ValueError: ``turn`` 为负，或某条判定的席位不在本国朝廷中。
        """
        if int(turn) < 0:
            raise ValueError(f"turn must be >= 0, got {turn}")
        cid = country_id or court_state.country_id
        by_id: dict[str, PredictionVerdict] = {}
        for v in verdicts:
            if v.seat not in court_state.seats:
                raise ValueError(
                    f"verdict for seat {v.seat.value} but country {cid} has no such seat"
                )
            by_id[v.prediction_id] = v

        t = self._constants.trust
        changes: list[SeatTrustChange] = []
        readbacks: list[TrustReadback] = []
        resolved_all: list[SeatPrediction] = []

        for seat in COURT_SEAT_ORDER:
            seat_state = court_state.seats.get(seat)
            if seat_state is None:
                continue
            before = float(seat_state.trust)
            after_forget = self.clamp(
                before + (float(t.initial) - before) * float(t.forgetting_rate)
            )
            running = after_forget
            hits = misses = indet = 0
            still_pending: list[SeatPrediction] = []
            seat_readbacks: list[TrustReadback] = []

            for pred in list(seat_state.pending_predictions):
                v = by_id.get(pred.prediction_id)
                if v is None or v.status is PredictionStatus.PENDING:
                    still_pending.append(_carry_evidence(pred, v))
                    continue
                step_before = running
                if v.status is PredictionStatus.HIT:
                    running = self.clamp(running + float(t.hit_increment))
                    hits += 1
                elif v.status is PredictionStatus.MISS:
                    running = self.clamp(running - float(t.miss_decrement))
                    misses += 1
                else:
                    indet += 1
                closed = pred.model_copy(
                    update={
                        "status": v.status,
                        "evaluated_turn": int(turn),
                        "evidence_event_ids": list(v.evidence_event_ids),
                        "verdict_reason_code": v.reason_code,
                    }
                )
                resolved_all.append(closed)
                seat_readbacks.append(
                    TrustReadback(
                        seat=seat,
                        turn=int(turn),
                        prediction_id=pred.prediction_id,
                        status=v.status,
                        evidence_event_ids=list(v.evidence_event_ids),
                        trust_before=step_before,
                        trust_after=running,
                        summary=_summarize(pred, v, step_before, running),
                    )
                )

            seat_state.pending_predictions = still_pending
            seat_state.trust = running
            if seat_readbacks:
                seat_state.last_readback = seat_readbacks[-1]
            readbacks.extend(seat_readbacks)
            changes.append(
                SeatTrustChange(
                    seat=seat,
                    trust_before=before,
                    trust_after=running,
                    hits=hits,
                    misses=misses,
                    indeterminate=indet,
                    forgetting_delta=after_forget - before,
                )
            )

        return TrustApplication(
            country_id=cid,
            turn=int(turn),
            changes=tuple(changes),
            readbacks=tuple(readbacks),
            resolved=tuple(resolved_all),
        )


def _carry_evidence(
    pred: SeatPrediction, verdict: Optional[PredictionVerdict]
) -> SeatPrediction:
    """未结案的预测留在 pending，但把本回合新收到的证据累积上去。

    跨回合观察窗口（外务威胁、财政地平线）靠的就是这个累积，
    否则到期那一回合只能看到最后一回合的事件，中间发生过什么全丢了。
    """
    if verdict is None or not verdict.evidence_event_ids:
        return pred
    merged = list(pred.evidence_event_ids)
    for eid in verdict.evidence_event_ids:
        if eid and eid not in merged:
            merged.append(eid)
    if len(merged) == len(pred.evidence_event_ids):
        return pred
    return pred.model_copy(update={"evidence_event_ids": merged})


def register_predictions(
    court_state: CourtState,
    predictions: Iterable[SeatPrediction],
) -> int:
    """把本回合新建的预测写入各席的 ``pending_predictions``（§10.1）。

    §10.1 明硬要求：待决预测一直留在 ``pending_predictions``，
    **不得每回合覆盖成「最后一句意见」**，所以这里只追加。

    Args:
        court_state: 本国朝廷状态，会被就地修改。
        predictions: 待登记的预测。

    Returns:
        实际登记的条数（已存在的同 ID 预测不重复登记）。

    Raises:
        ValueError: 预测的席位不在本国朝廷中。
    """
    added = 0
    for pred in predictions:
        seat_state = court_state.seats.get(pred.seat)
        if seat_state is None:
            raise ValueError(
                f"cannot register prediction for absent seat {pred.seat.value} "
                f"in country {court_state.country_id}"
            )
        existing = {p.prediction_id for p in seat_state.pending_predictions}
        if pred.prediction_id in existing:
            log.debug("prediction %s already registered; skipped", pred.prediction_id)
            continue
        seat_state.pending_predictions = list(seat_state.pending_predictions) + [pred]
        added += 1
    return added


def void_pending_predictions(
    seat_state: CourtSeatState, *, turn: int, reason_code: str
) -> tuple[list[SeatPrediction], list[str]]:
    """把一席的全部待决预测置为 ``VOIDED``（§11.2 换人时调用）。

    §11.2：未决预测改为失效状态并**保留来源**。因此这里只改
    ``status`` / ``evaluated_turn`` / ``verdict_reason_code``，
    ``source_memo_field``、``created_turn``、``seat`` 一律原样保留。

    Args:
        seat_state: 席位状态，会被就地清空 ``pending_predictions``。
        turn: 失效发生的回合。
        reason_code: 写入 ``verdict_reason_code`` 的原因码。

    Returns:
        ``(已失效的预测副本, 失效的预测 ID 列表)``。
    """
    voided: list[SeatPrediction] = []
    for pred in list(seat_state.pending_predictions):
        voided.append(
            pred.model_copy(
                update={
                    "status": PredictionStatus.VOIDED,
                    "evaluated_turn": int(turn),
                    "verdict_reason_code": reason_code,
                }
            )
        )
    seat_state.pending_predictions = []
    return voided, [p.prediction_id for p in voided]


__all__ = [
    "READBACK_SUMMARY_MAX_CHARS",
    "SeatTrustChange",
    "TrustApplication",
    "TrustPolicy",
    "register_predictions",
    "void_pending_predictions",
]
