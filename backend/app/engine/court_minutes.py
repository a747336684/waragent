"""朝议纪要的确定性渲染（施工文档 §12.1 / §12.2）。

§12.1 把纪要写死为**固定五段**，本模块逐段落实：

1. 奏报摘要（四席按急迫度降序；同急迫度按固定席位顺序；称病/修复/字段夹回不得省略）
2. 两条线（财政/内政上限、未知项、退化来源）
3. 君主裁断（采纳/驳回/未说明席位、官方命令、理由、旧校验修复/HOLD 状态）
4. 越线与执行偏移（预计越线、实际越线、阳奉阴违前后值、无适用命令）
5. 上回合回读（预测结论、证据、信任变化、人事更替）

两条硬约束：

- **不额外调一次 LLM**。纪要是对已有结构化数据的重排，全程纯函数、可重放。
- **不泄内部量**。执念真值、候补池、概率阈值一律不进纪要正文（§10.2 / §17.3）；
  原始提示与原始模型响应只在诊断接口看得到（§12.2）。
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Iterable, Mapping, Optional, Sequence

from app.agents.court_ruling_normalizer import (
    WARN_HOLD_DOWNGRADED,
    truncate_ruling_reason,
)
from app.domain.court import (
    MINISTER_SEATS,
    CourtRuling,
    CourtSeat,
    ReplacementRecord,
    RulingDisposition,
    SeatOutcome,
    TrustReadback,
)
from app.domain.court_memos import AdvisoryLimits, LimitSource
from app.agents.lexicon import era_key, term_for
from app.domain.court_minutes import CourtMinute, CourtRulingSummary, MemoSummary
from app.domain.execution import AdvisoryLineReport, ExecutionDeviation

MINUTE_ID_SALT: str = "court-minute-v1"
"""纪要 ID 的硬编码盐。"""

_SEAT_RANK: dict[CourtSeat, int] = {s: i for i, s in enumerate(MINISTER_SEATS)}


def minute_id_for(*, simulation_id: str, turn: int, country_id: str) -> str:
    """纪要的**确定性** ID。

    同一（模拟，回合，国家）永远得到同一个 ID，配合 ``CourtMinuteRepo``
    的 ``INSERT OR REPLACE`` 就能满足 §16.2 第 7 条：重放同一幂等键不会出现
    第二份纪要。

    Args:
        simulation_id: 模拟 ID。
        turn: 回合号。
        country_id: 国家 ID。

    Returns:
        形如 ``cm_xxxxxxxxxxxxxxxx`` 的 ID。

    Raises:
        ValueError: ``simulation_id`` 或 ``country_id`` 为空。
    """
    if not simulation_id:
        raise ValueError("simulation_id must not be empty")
    if not country_id:
        raise ValueError("country_id must not be empty")
    raw = "|".join([MINUTE_ID_SALT, simulation_id, str(int(turn)), country_id])
    return "cm_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _fmt_num(value: object) -> str:
    """把数值渲染成纪要里的短字符串（整数不拖小数尾巴）。"""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if float(value).is_integer() else f"{value:.2f}"
    return str(value)


def _war_lines(memo) -> list[str]:
    """军务席的「请求/上限」行。"""
    lines: list[str] = []
    for p in memo.proposals:
        parts = [p.action]
        if p.target:
            parts.append(f"目标 {p.target}")
        if p.commitment is not None:
            parts.append(f"投入 {_fmt_num(p.commitment)}")
        lines.append("提议：" + "，".join(parts))
    lines.append(f"请款：金 {_fmt_num(memo.budget_request_gold)}")
    estimated_gold = (
        _fmt_num(memo.estimated_mobilization_gold)
        if memo.estimated_mobilization_gold is not None
        else "未知"
    )
    estimated_stability = (
        _fmt_num(memo.estimated_mobilization_stability_cost)
        if memo.estimated_mobilization_stability_cost is not None
        else "未知"
    )
    lines.append(
        f"系统核算动员：新增征召 {_fmt_num(memo.budget_request_manpower)}，"
        f"金 {estimated_gold}，稳定损失 {estimated_stability}"
    )
    return lines


def _finance_lines(memo) -> list[str]:
    """财政席的「请求/上限」行。"""
    lines = [
        f"上限：金 {_fmt_num(memo.ceiling_gold)}，"
        f"人力 {_fmt_num(memo.ceiling_manpower)}，"
        f"粮 {_fmt_num(memo.ceiling_food)}",
        f"赤字判定：{memo.deficit_verdict.value}",
    ]
    if memo.deficit_forecast_turns is not None:
        lines.append(f"预计 {memo.deficit_forecast_turns} 回合后见底")
    if memo.cut_seat is not None:
        lines.append(
            f"削减：{memo.cut_seat.value} −{_fmt_num(memo.cut_gold)}"
            + (f"（{memo.cut_reason}）" if memo.cut_reason else "")
        )
    if memo.revenue_note:
        lines.append(f"进项：{memo.revenue_note}")
    return lines


def _foreign_lines(memo) -> list[str]:
    """外务席的「请求/上限」行。"""
    lines: list[str] = []
    if memo.threat_ranking:
        lines.append("威胁排序：" + " > ".join(memo.threat_ranking))
    for p in memo.proposals:
        parts = [p.action]
        if p.target_country_id:
            parts.append(f"对 {p.target_country_id}")
        if p.content:
            parts.append(p.content)
        lines.append("提议：" + "，".join(parts))
    if memo.reputation_cost:
        lines.append(f"信誉代价：{memo.reputation_cost}")
    lines.append(f"请款：金 {_fmt_num(memo.budget_request_gold)}")
    return lines


def _interior_lines(memo) -> list[str]:
    """内政席的「请求/上限」行。"""
    lines = [
        f"动员上限：人力 {_fmt_num(memo.mobilization_limit_manpower)}，"
        f"稳定代价 {_fmt_num(memo.mobilization_stability_cost)}",
        f"政府状态判定：{memo.stability_verdict.value}",
    ]
    if memo.stability_forecast_turns is not None:
        lines.append(f"预计 {memo.stability_forecast_turns} 回合后生变")
    for m in memo.faction_mood:
        lines.append(f"派系：{m.faction} — {m.attitude.value}")
    if memo.long_term_note:
        lines.append(f"长期：{memo.long_term_note}")
    return lines


_LINE_BUILDERS = {
    CourtSeat.WAR_MINISTER: _war_lines,
    CourtSeat.FINANCE_MINISTER: _finance_lines,
    CourtSeat.FOREIGN_MINISTER: _foreign_lines,
    CourtSeat.INTERIOR_MINISTER: _interior_lines,
}


def advisory_line_texts(limits: AdvisoryLimits) -> list[str]:
    """把两条咨询线渲染成纪要第二段的人读行（§12.1 第二段）。

    §12.1 要求这一段同时交代「上限」「未知项」「退化来源」。
    ``UNKNOWN`` 一律写成「未知」，**不得用 0 冒充**（§2.5）。

    Args:
        limits: 本国本回合的咨询上限。

    Returns:
        可直接展示的字符串列表。
    """

    def _v(value: Optional[float]) -> str:
        return "未知" if value is None else _fmt_num(value)

    def _src(source: LimitSource) -> str:
        return "" if source is LimitSource.MEMO else f"（来源 {source.value}）"

    return [
        f"财政线：金 {_v(limits.finance_gold)}，"
        f"人力 {_v(limits.finance_manpower)}，"
        f"粮 {_v(limits.finance_food)}{_src(limits.finance_source)}",
        f"内政线：可动员人力 {_v(limits.interior_manpower)}"
        f"{_src(limits.interior_source)}",
        f"稳定代价：{_v(limits.stability_cost)}"
        f"{_src(limits.stability_cost_source)}",
    ]


def _memo_summary(seat: CourtSeat, result) -> MemoSummary:
    """把一席的 :class:`SeatResult` 压成纪要摘要。

    称病席位仍然出现在纪要里（§12.1：称病不得省略），但不伪造急迫度与内容。

    Args:
        seat: 席位。
        result: 该席的 ``SeatResult``（鸭子类型：需 ``memo`` / ``outcome`` / ``reason``）。

    Returns:
        一条 :class:`MemoSummary`。
    """
    memo = getattr(result, "memo", None)
    outcome = result.outcome
    if memo is None:
        # §2.5 失败不造假：只报席位与原因，其余字段保持空。
        return MemoSummary(
            seat=seat,
            outcome=outcome,
            urgency=None,
            request_or_limit_lines=(
                [f"本回合无奏：{result.reason}"] if result.reason else []
            ),
        )
    builder = _LINE_BUILDERS.get(seat)
    return MemoSummary(
        seat=seat,
        outcome=outcome,
        urgency=int(memo.urgency),
        stance=memo.stance,
        assessment=memo.assessment,
        request_or_limit_lines=builder(memo) if builder else [],
        risk_if_ignored=memo.risk_if_ignored,
        to_monarch=memo.to_monarch,
        normalization_warnings=list(memo.normalization_warnings),
    )


def _summary_sort_key(summary: MemoSummary) -> tuple[int, int, int]:
    """急迫度降序，同急迫度按固定席位顺序；无急迫度（称病）排最后。"""
    has_urgency = 0 if summary.urgency is not None else 1
    rank = -int(summary.urgency) if summary.urgency is not None else 0
    return (has_urgency, rank, _SEAT_RANK[summary.seat])


def _ruling_summary(
    ruling: Optional[CourtRuling],
    *,
    official_command_id: str,
    validation_repair_used: bool,
) -> CourtRulingSummary:
    """构造纪要第三段（君主裁断）。

    君主称病时 ``ruling is None``，四席一律记 ``UNSTATED``：
    没听到表态就是没听到，不得默认成采纳（§5.5）。

    Args:
        ruling: 归一后的裁断，可为 ``None``。
        official_command_id: 官方命令的 ID。
        validation_repair_used: 君主响应是否走了一次结构修复。

    Returns:
        一份 :class:`CourtRulingSummary`。
    """
    if ruling is None:
        return CourtRulingSummary(
            dispositions={s: RulingDisposition.UNSTATED for s in MINISTER_SEATS},
            official_command_id=official_command_id,
            validation_repair_used=validation_repair_used,
        )
    reason, truncated = truncate_ruling_reason(ruling.reason)
    return CourtRulingSummary(
        dispositions={s: ruling.disposition_of(s) for s in MINISTER_SEATS},
        official_command_id=official_command_id,
        reason=reason,
        reason_truncated=truncated,
        validation_repair_used=validation_repair_used,
        hold_downgraded=WARN_HOLD_DOWNGRADED in ruling.normalization_warnings,
    )


def _era_transition_line(simulation_id: str, turn: int, country_id: str) -> str:
    """把本回合的时代跃迁渲成纪要第 1 段的一行。没跃迁则返回空串。

    【自行决断 D-176】本函数自去 ``civ_court_hooks`` 的模块缓冲区取数，而不是由调用方传入：
    ``build_court_minute`` 的唯一调用点在 ``turn_orchestrator.py``，而那个文件对 B 冻结（§2.3）。
    因此新参数必须带默认值且默认路径自己能跑通；反之就要改 A 的文件。

    译名过 ``era.<id>.name`` 词表。B5 交 ``lexicon.yaml`` 之前这里回退为键本身，
    这是 ``term_for`` 的三级兑底口径（D-156）：宁可先显示一个键，不可显示空白。
    """
    # 局部 import：``engine.civ_court_hooks`` 依赖链比本模块长（摸到 domain.civ 与修正栈），
    # 提到文件头会让纪要模块白白背上一整条链。
    from app.engine.civ_court_hooks import era_transition_note

    note = era_transition_note(simulation_id, turn, country_id)
    if note is None:
        return ""
    from_name = term_for(era_key(note.from_era)) if note.from_era else ""
    to_name = term_for(era_key(note.to_era))
    if not from_name:
        return f"时代：入 {to_name}。"
    return f"时代：自 {from_name} 入 {to_name}。"


def _ledger_change_lines(simulation_id: str, turn: int, country_id: str) -> list[str]:
    from app.engine.civ_court_hooks import ledger_change_notes
    notes = sorted(ledger_change_notes(simulation_id, turn, country_id),
                   key=lambda n: (n.pair_key, n.entry_id))
    if not notes:
        return []
    lines = [f"历史账：{notes[0].summary or notes[0].cause}。"]
    if len(notes) >= 2:
        suffix = f"（另有 {len(notes)-2} 笔）" if len(notes) > 2 else ""
        lines.append(f"历史账：{notes[1].summary or notes[1].cause}。{suffix}")
    return lines


def _reign_goal_result_line(simulation_id: str, turn: int, country_id: str) -> str:
    from app.engine.civ_court_hooks import reign_goal_result_note

    result = reign_goal_result_note(simulation_id, turn, country_id)
    if result is None:
        return ""
    verdict = "达成" if result.fulfilled else "未达成"
    return (
        f"本朝之志：{result.goal_id}，{verdict}；"
        f"{result.metric}={_fmt_num(result.actual)}/{_fmt_num(result.target)}。"
    )


def build_court_minute(
    *,
    simulation_id: str,
    country_id: str,
    turn: int,
    session_id: str,
    seat_results: Mapping[CourtSeat, object],
    limits: AdvisoryLimits,
    ruling: Optional[CourtRuling],
    official_command_id: str,
    line_report: Optional[AdvisoryLineReport] = None,
    deviations: Sequence[ExecutionDeviation] = (),
    readbacks: Iterable[TrustReadback] = (),
    replacements: Sequence[ReplacementRecord] = (),
    era_transition_line: Optional[str] = None,
    ledger_change_lines: Optional[Sequence[str]] = None,
    reign_goal_result_line: Optional[str] = None,
    created_at: Optional[datetime] = None,
) -> CourtMinute:
    """渲染一国一回合的朝议纪要（施工文档 §12.1）。

    纯函数：不读库、不发网络、不调 LLM。同样的输入永远得到同样的纪要
    （``created_at`` 除外，可显式传入以便重放比对）。

    Args:
        simulation_id: 模拟 ID。
        country_id: 国家 ID。
        turn: 回合号，必须 >= 1。
        session_id: 本国本回合的朝议会话 ID。
        seat_results: 席位 -> ``SeatResult`` 映射（需具备 ``memo`` / ``outcome`` /
            ``reason`` 三个属性）。
        limits: 两条咨询线。
        ruling: 归一后的君主裁断；君主称病时为 ``None``。
        official_command_id: 官方命令 ID。
        line_report: 越线报告；缺省时生成一份空报告。
        deviations: 本国本回合的阳奉阴违记录。
        readbacks: 本回合应用信任策略后产生的回读。
        replacements: 本回合的人事更替记录。
        era_transition_line: 时代跃迁行；缺省（``None``）时自去
            ``civ_court_hooks`` 的本回合缓冲区取。传空串可强制不写这一行。
        created_at: 创建时间；缺省取当前 UTC 时间。

    Returns:
        一份完整的 :class:`CourtMinute`。

    Raises:
        ValueError: ``turn`` 小于 1，或四席摘要出现重复席位。
    """
    if int(turn) < 1:
        raise ValueError(f"court minutes start at turn 1, got {turn}")

    if era_transition_line is None:
        era_transition_line = _era_transition_line(simulation_id, int(turn), country_id)
    if ledger_change_lines is None:
        ledger_change_lines = _ledger_change_lines(simulation_id, int(turn), country_id)
    else:
        ledger_change_lines = list(ledger_change_lines)[:2]
    if reign_goal_result_line is None:
        reign_goal_result_line = _reign_goal_result_line(
            simulation_id, int(turn), country_id
        )

    summaries = [
        _memo_summary(seat, seat_results[seat])
        for seat in MINISTER_SEATS
        if seat in seat_results
    ]
    summaries.sort(key=_summary_sort_key)

    monarch_result = seat_results.get(CourtSeat.MONARCH)
    repair_used = (
        monarch_result is not None
        and getattr(monarch_result, "outcome", None) is SeatOutcome.REPAIRED
    )

    return CourtMinute(
        era_transition_line=era_transition_line,
        ledger_change_lines=list(ledger_change_lines),
        reign_goal_result_line=reign_goal_result_line,
        id=minute_id_for(
            simulation_id=simulation_id, turn=turn, country_id=country_id
        ),
        simulation_id=simulation_id,
        turn=int(turn),
        country_id=country_id,
        session_id=session_id,
        memo_summaries=summaries,
        advisory_lines=limits,
        ruling=_ruling_summary(
            ruling,
            official_command_id=official_command_id,
            validation_repair_used=repair_used,
        ),
        line_report=(
            line_report
            if line_report is not None
            else AdvisoryLineReport(country_id=country_id, turn=int(turn))
        ),
        deviations=list(deviations),
        readbacks=list(readbacks),
        replacements=list(replacements),
        created_at=created_at or datetime.now(timezone.utc),
    )


__all__ = [
    "MINUTE_ID_SALT",
    "advisory_line_texts",
    "build_court_minute",
    "minute_id_for",
]
