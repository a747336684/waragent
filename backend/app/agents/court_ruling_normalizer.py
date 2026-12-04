"""君主裁断元数据归一（施工文档 §5.5 / Commit 5 `monarch-ruling-compatibility`）。

本模块是**旁路层**。它只在旧 16 个错误码判定**之后**才被调用，
``action_validator`` 完全不感知它的存在。由此得到 §5.5 要求的两条性质：

- 逐席裁断字段（兼容旧 ``ADOPTED_FROM`` / ``REJECTED``）全部写坏时，
  合法的旧 ``<DECISION>`` 仍然 ``COMPLETED``；
- 非法的旧动作仍然按原错误码走一次修复，修不好再降级为 HOLD。

§5.5 的四条归一规则逐条落实在 :meth:`CourtRulingNormalizer.normalize`：

1. 合法席位去重——同一行内重复只算一次，留 ``DUPLICATE`` 警告；
2. 同一席同时出现在两行时记 ``UNSTATED``，留 ``CONFLICT`` 警告；
3. 缺席位**不触发**旧决策修复，记 ``UNSTATED`` 并留警告；
4. 理由超长**只截断纪要副本**（:func:`truncate_ruling_reason`），
   ``CourtRuling.reason`` 与 ``AgentCall.raw_response`` 一律保留官方原文。

归一结果由 :mod:`app.agents.repair` 附到 ``TurnCommandSet.court_ruling``。

§2 不变量对齐：本模块**不新增任何 ValidationCode**（§8.1 明令禁止），
所有异常一律降格为 ``normalization_warnings`` 里的一条字符串痕迹。
"""
from __future__ import annotations

from typing import Iterable, Optional

from app.agents.response_parser import RULING_FIELD_KEYS, ParsedDecision
from app.domain.court import (
    MINISTER_SEATS,
    CourtRuling,
    CourtSeat,
    RulingDisposition,
)

# 提示词文档附录 E 第 7 条：``RULING_REASON`` 不超 120 字。
# 只用于**纪要副本**的截断；官方原始响应不受影响（§5.5）。
RULING_REASON_MAX_CHARS = 120

# 警告词表。词法沿用 Commit 3 的 ``memo_validator``（``<类别>:<字段>:<取值>``），
# 以便纪要与诊断页用同一套前缀分组渲染。
WARN_NO_RULING_FIELDS = "NO_RULING_FIELDS"
WARN_MISSING_REASON = "MISSING_FIELD:RULING_REASON"
WARN_HOLD_DOWNGRADED = "HOLD_DOWNGRADED"


def _warn_duplicate(field_name: str, seat: CourtSeat) -> str:
    return f"DUPLICATE:{field_name}:{seat.value}"


def _warn_monarch(field_name: str) -> str:
    return f"MONARCH_NOT_A_SUBJECT:{field_name}"


def _warn_unknown(token: str) -> str:
    return f"UNKNOWN_SEAT:{token}"


def _warn_invalid_disposition(token: str) -> str:
    return f"INVALID_DISPOSITION:{token}"


def _warn_conflict(seat: CourtSeat) -> str:
    return f"CONFLICT:{seat.value}"


def _warn_unstated(seat: CourtSeat) -> str:
    return f"UNSTATED:{seat.value}"


def _warn_truncated(original_len: int, limit: int) -> str:
    return f"TRUNCATED:RULING_REASON:{original_len}->{limit}"


def has_ruling_metadata(parsed: Optional[ParsedDecision]) -> bool:
    """判断一次解析结果是否**带有**裁断元数据。

    只看三行字段有没有出现过，不看内容是否合法：写坏了也算「带了」，
    这样才能把「模型漏写整段」与「模型写了但写坏」区分开来（§2「所有降级留痕」）。

    Args:
        parsed: :func:`app.agents.response_parser.parse` 的结果；允许 ``None``。

    Returns:
        bool: 任一逐席/旧式裁断字段或 ``RULING_REASON`` 出现时为真。
    """
    if parsed is None:
        return False
    present = getattr(parsed, "fields_present", None) or set()
    return bool(set(present) & RULING_FIELD_KEYS)


def truncate_ruling_reason(
    reason: str, *, max_chars: int = RULING_REASON_MAX_CHARS
) -> tuple[str, bool]:
    """为**纪要副本**截断裁断理由。

    §5.5：「理由超长只截断纪要副本，不改官方原始响应」。因此本函数
    不会写回 :class:`~app.domain.court.CourtRuling`，调用方拿到的是一个新字符串。

    Args:
        reason: 官方原始理由，允许空串。
        max_chars: 字符上限，缺省 :data:`RULING_REASON_MAX_CHARS`。

    Returns:
        tuple[str, bool]: ``(纪要用理由, 是否发生了截断)``。

    Raises:
        ValueError: ``max_chars`` 小于 1。
    """
    if int(max_chars) < 1:
        raise ValueError(f"max_chars 必须 >= 1，实为 {max_chars!r}")
    text = reason or ""
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


class CourtRulingNormalizer:
    """把 ``<DECISION>`` 末尾三行归一成一份 :class:`CourtRuling`（§5.5）。

    无状态，可跨国家、跨回合复用；三波调度下多线程共享也是安全的。
    """

    def __init__(self, *, reason_max_chars: int = RULING_REASON_MAX_CHARS) -> None:
        """构造归一器。

        Args:
            reason_max_chars: 纪要副本的理由字符上限。

        Raises:
            ValueError: 上限小于 1。
        """
        if int(reason_max_chars) < 1:
            raise ValueError(f"reason_max_chars 必须 >= 1，实为 {reason_max_chars!r}")
        self.reason_max_chars = int(reason_max_chars)

    def _collect(
        self, seats: Iterable[CourtSeat], field_name: str
    ) -> tuple[frozenset[CourtSeat], list[str]]:
        """去重一行席位名，剔除君主，并产出痕迹。

        Args:
            seats: 解析器按出现顺序给出的席位（可能含重复与君主）。
            field_name: ``ADOPTED_FROM`` 或 ``REJECTED``，只用于拼警告。

        Returns:
            tuple: ``(去重后的四臣集合, 警告列表)``。警告顺序即出现顺序，确定性成立。
        """
        seen: set[CourtSeat] = set()
        warnings: list[str] = []
        monarch_flagged = False
        for seat in seats or ():
            if seat is CourtSeat.MONARCH:
                # CourtRuling 契约禁止携带君主处置：君主裁的是别人，不裁自己。
                if not monarch_flagged:
                    warnings.append(_warn_monarch(field_name))
                    monarch_flagged = True
                continue
            if seat in seen:
                warnings.append(_warn_duplicate(field_name, seat))
                continue
            seen.add(seat)
        return frozenset(seen), warnings

    def normalize(
        self,
        parsed: Optional[ParsedDecision],
        *,
        extra_warnings: Iterable[str] = (),
    ) -> CourtRuling:
        """把解析结果归一为一份四席齐备的裁断。

        本方法**永远**返回一份合法的 :class:`CourtRuling`：四位大臣一个不少，
        认不出来的一律记 ``UNSTATED``。它不抛业务异常，也不请求任何修复——
        §5.5 明确要求「缺席位不触发旧决策修复」。

        Args:
            parsed: 已通过（或已失败于）旧校验的解析结果。
            extra_warnings: 调用方补充的痕迹，例如 :data:`WARN_HOLD_DOWNGRADED`。

        Returns:
            CourtRuling: ``dispositions`` 覆盖四位大臣，``reason`` 为官方原文（未截断）。

        Raises:
            ValueError: ``parsed`` 为 ``None``——那是调用方的编排错误，不得静默。
        """
        if parsed is None:
            raise ValueError("CourtRulingNormalizer.normalize 需要一个 ParsedDecision")

        warnings: list[str] = []
        if not has_ruling_metadata(parsed):
            warnings.append(WARN_NO_RULING_FIELDS)

        adopted, adopted_warns = self._collect(
            getattr(parsed, "adopted_from", ()), "ADOPTED_FROM"
        )
        rejected, rejected_warns = self._collect(
            getattr(parsed, "rejected", ()), "REJECTED"
        )
        warnings.extend(adopted_warns)
        warnings.extend(rejected_warns)
        for token in getattr(parsed, "ruling_unknown_tokens", ()) or ():
            warnings.append(_warn_unknown(token))
        for token in getattr(parsed, "ruling_invalid_dispositions", ()) or ():
            warnings.append(_warn_invalid_disposition(token))

        dispositions: dict[CourtSeat, RulingDisposition] = {}
        direct = getattr(parsed, "ruling_dispositions", {}) or {}
        # 固定按 MINISTER_SEATS 顺序遍历：警告顺序与字典顺序都必须确定（§2 确定性）。
        for seat in MINISTER_SEATS:
            # 新协议逐席状态优先；旧两行仅作向后兼容和混合输出的逐席回退。
            if seat.value in getattr(parsed, "fields_present", set()):
                disposition = direct.get(seat)
                if disposition is None:
                    dispositions[seat] = RulingDisposition.UNSTATED
                    warnings.append(_warn_unstated(seat))
                else:
                    dispositions[seat] = disposition
                continue
            in_adopted = seat in adopted
            in_rejected = seat in rejected
            if in_adopted and in_rejected:
                dispositions[seat] = RulingDisposition.UNSTATED
                warnings.append(_warn_conflict(seat))
            elif in_adopted:
                dispositions[seat] = RulingDisposition.ADOPTED
            elif in_rejected:
                dispositions[seat] = RulingDisposition.REJECTED
            else:
                dispositions[seat] = RulingDisposition.UNSTATED
                warnings.append(_warn_unstated(seat))

        reason = (getattr(parsed, "ruling_reason", None) or "").strip()
        if not reason:
            # 提示词第 12 条禁止空话；写不出理由本身就是一条要留档的痕迹。
            warnings.append(WARN_MISSING_REASON)
        elif len(reason) > self.reason_max_chars:
            # 只留痕，不在这里截断——官方原文必须原样保存（§5.5）。
            warnings.append(_warn_truncated(len(reason), self.reason_max_chars))

        warnings.extend(w for w in extra_warnings if w)
        return CourtRuling(
            dispositions=dispositions,
            reason=reason,
            normalization_warnings=warnings,
        )

    def summary_reason(self, ruling: CourtRuling) -> tuple[str, bool]:
        """取纪要副本用的理由。

        Args:
            ruling: 已归一的裁断。

        Returns:
            tuple[str, bool]: ``(纪要用理由, 是否被截断)``，供 Commit 8 填
            ``CourtRulingSummary.reason`` 与 ``reason_truncated``。

        Raises:
            ValueError: ``ruling`` 为 ``None``。
        """
        if ruling is None:
            raise ValueError("summary_reason 需要一份 CourtRuling")
        return truncate_ruling_reason(ruling.reason, max_chars=self.reason_max_chars)


# 进程级共享实例：无状态，省掉每回合每国一次构造。
_DEFAULT_NORMALIZER = CourtRulingNormalizer()


def normalize_court_ruling(
    parsed: Optional[ParsedDecision],
    *,
    extra_warnings: Iterable[str] = (),
) -> CourtRuling:
    """:meth:`CourtRulingNormalizer.normalize` 的模块级快捷入口。

    Args:
        parsed: 已解析的 ``<DECISION>``。
        extra_warnings: 调用方补充的痕迹。

    Returns:
        CourtRuling: 四席齐备的归一结果。

    Raises:
        ValueError: ``parsed`` 为 ``None``。
    """
    return _DEFAULT_NORMALIZER.normalize(parsed, extra_warnings=extra_warnings)


__all__ = [
    "RULING_REASON_MAX_CHARS",
    "WARN_HOLD_DOWNGRADED",
    "WARN_MISSING_REASON",
    "WARN_NO_RULING_FIELDS",
    "CourtRulingNormalizer",
    "has_ruling_metadata",
    "normalize_court_ruling",
    "truncate_ruling_reason",
]
