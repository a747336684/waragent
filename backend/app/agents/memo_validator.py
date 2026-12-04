"""奏报按席位分型、夹回与截断（施工文档 §5.3、§5.4）。

本模块把 :mod:`app.agents.memo_parser` 产出的「字段名 → 原始字符串」分型为
:mod:`app.domain.court_memos` 的四类奏报 DTO，并执行三件事：

1. **必填行检查**（§5.3 降级规则第 1 条）：必填行缺失 → 抛
   :class:`MemoValidationFailure`，由 :mod:`app.agents.minister_repair`
   决定修一次还是判 ``SICK``。
2. **夹回**（§5.3 降级规则第 3 条）：数字超区间夹回合法区间，写
   ``normalization_warnings``。
3. **文本上限截断**：Commit 1 的 C-05 把截断推给本模块，此处落地。

另提供 §5.4 的称病回退：:func:`build_advisory_limits`。

**不做**的事：

- 不引用、不扩充旧 16 个 ``ValidationCode``（§2.2 / §8.1 不变式）。本模块自带
  只有四个成员的 :class:`MemoIssue`，与它们无交集（D-19）。
- 不把大臣之言变成硬约束（§2.4 线不是墙）：非法动作名、未知目标、未知国家
  只被丢弃并留痕，不判整席失败。
- 不伪造奏报（§2.5）：无法分型就抛错，绝不补一份「合理默认奏报」。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Mapping

from app.agents.memo_parser import (
    MEMO_FIELDS_BY_SEAT,
    ParsedMemo,
    normalize_digits,
    normalize_key,
    normalize_none,
    normalize_separators,
    seat_of,
    split_segments,
)
from app.domain.court import CourtSeat
from app.domain.court_memos import (
    ASSESSMENT_MAX_CHARS,
    CUT_REASON_MAX_CHARS,
    FACTION_MOOD_MAX_ENTRIES,
    FOREIGN_MEMO_MAX_PROPOSALS,
    LONG_TERM_NOTE_MAX_CHARS,
    REPUTATION_COST_MAX_CHARS,
    REVENUE_NOTE_MAX_CHARS,
    RISK_IF_IGNORED_MAX_CHARS,
    STANCE_MAX_CHARS,
    THREAT_RANKING_MAX_ENTRIES,
    TO_MONARCH_MAX_CHARS,
    WAR_MEMO_MAX_PROPOSALS,
    AdvisoryLimits,
    CourtMemo,
    DeficitVerdict,
    FactionAttitude,
    FactionMood,
    FinanceMemo,
    ForeignMemo,
    ForeignMemoProposal,
    InteriorMemo,
    LimitSource,
    WarMemo,
    WarMemoProposal,
    WorksRequest,
)
from app.domain.enums import FacilityKind, GovernmentStatus

# 外交建议的「内容」段上限。提示词文档附录 C 未给这一段字数，但它会被搬进君主
# 提示词的奏报段（附录 E），不设上限等于把 §16.2 的提示词预算交给模型自己决定。
# 取与 ``TO_MONARCH`` 同数量级的 200。详见 ``docs/DECISIONS.md`` D-21。
DIPLOMATIC_CONTENT_MAX_CHARS: int = 200

URGENCY_MIN: int = 1
URGENCY_MAX: int = 5

_NUMBER_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


class MemoIssue(str, Enum):
    """奏报的**结构性**问题分类（施工文档 §5.3）。

    只有这四种会导致整席失败。夹回、截断、丢弃非法建议都不在此列——
    它们只进 ``normalization_warnings``。

    本枚举与 ``action_validator.ValidationCode`` 的 16 个错误码**无任何关系**：
    施工文档 §8.1 明令禁止扩充那一集合。
    """

    NO_MEMO_BLOCK = "NO_MEMO_BLOCK"
    SEAT_MISMATCH = "SEAT_MISMATCH"
    MISSING_FIELD = "MISSING_FIELD"
    MALFORMED_FIELD = "MALFORMED_FIELD"


class MemoValidationFailure(Exception):
    """奏报无法分型。

    Attributes:
        issue: 问题分类。
        seat: 本次期待的席位。
        fields: 涉及的字段名，供 :mod:`app.agents.minister_repair`
            生成只说结构、不说战略的修复提示。
        detail: 人可读说明，写入 ``AgentCall.parse_errors``。
    """

    def __init__(
        self,
        issue: MemoIssue,
        *,
        seat: CourtSeat,
        fields: tuple[str, ...] = (),
        detail: str = "",
    ) -> None:
        self.issue = issue
        self.seat = seat
        self.fields = tuple(fields)
        self.detail = detail
        super().__init__(
            f"{issue.value}[{seat.value}] {', '.join(self.fields)} {detail}".strip()
        )


@dataclass(frozen=True)
class MemoContext:
    """分型一份奏报所需的事实边界。

    只携带**本席看得见**的事实（施工文档 §6.1 席位信息边界）。
    ``court_state_compiler.memo_context_for()`` 负责从席位视图包构造它，
    本模块不反向依赖编译器，避免循环引用。

    Attributes:
        seat: 本次期待的席位；必须是四臣之一。
        legal_military_actions: 合法军事动作名 → 合法目标 ID 元组。
        legal_diplomatic_actions: 合法外交动作名 → 合法对象国 ID 元组。
        known_country_ids: 该席可见的国家 ID 全集。
        known_faction_names: 内政仪表盘列出的派系名。
        faction_mood_facts_available: 是否实际提供了派系态度事实；只有名称时为 ``False``。
        prediction_horizon_turns: 本局尚可机械判定的预测回合数；``None`` 代表调用方未提供边界。
        commitment_ranges: 动作名 → commitment 的合法区间。
        stock_gold: 回合初国库真实存量（财政上限不得凭空开高）。
        stock_manpower: 回合初预备人力真实存量。
        stock_food: 回合初粮仓真实存量。
        mobilize_ratio_default: MOBILIZE 未显式填写 commitment 时的引擎默认比例。
        mobilize_cost_per_troop: 每名新兵的引擎征召费用。
        mobilize_stability_cost: 每次 MOBILIZE 的引擎稳定度代价。
        civ_enabled: 文明层开关（``world.ruleset_id`` 非空，契约 §4.3）。为假时内政三行
            既不入模板也不解析，且**不计「可选字段缺失」告警**——那三行在空规则包下
            根本没被要求过，报告它们缺失会把兼容局的每一份内政奏报都污上三条噪声。
        max_proposed_works_per_turn: ``PROPOSED_WORKS`` 本回合最多几项（规则包槽位）。
        known_cell_keys: 本席仪表盘列出的可营造格键全集；为空集代表调用方未提供这项事实。
        researchable_tech_ids: 本国当前可研科技 ID 全集；为空集代表还没有可研清单这个事实源。
    """

    seat: CourtSeat
    legal_military_actions: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    legal_diplomatic_actions: Mapping[str, tuple[str, ...]] = field(
        default_factory=dict
    )
    known_country_ids: frozenset[str] = frozenset()
    known_faction_names: frozenset[str] = frozenset()
    faction_mood_facts_available: bool = False
    prediction_horizon_turns: int | None = None
    commitment_ranges: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    stock_gold: int = 0
    stock_manpower: int = 0
    stock_food: int = 0
    mobilize_ratio_default: float | None = None
    mobilize_cost_per_troop: float | None = None
    mobilize_stability_cost: float | None = None
    # ---- 文明层（冻结契约 §4.3 / §5.1）。全部带缺省值：旧调用零改动。
    civ_enabled: bool = False
    max_proposed_works_per_turn: int = 0
    known_cell_keys: frozenset[str] = frozenset()
    researchable_tech_ids: frozenset[str] = frozenset()
    # ---- 文明层（冻结契约 §4.3 / §5.1）。全部带缺省值：旧调用零改动。
    civ_enabled: bool = False
    max_proposed_works_per_turn: int = 0
    known_cell_keys: frozenset[str] = frozenset()
    researchable_tech_ids: frozenset[str] = frozenset()


# 必填行：**行缺失**才判结构失败；行存在但填 ``NONE`` 不在此列（D-18）。
# - 军务：没有 PROPOSED_ACTION_1 就不是一份请战的奏；BUDGET_REQUEST 是部长制的枢纽。
# - 财政：BUDGET_CEILING 是它存在的全部理由；DEFICIT_FORECAST 的 verdict 无默认值，
#   凭空填 SOLVENT 就是造假（§2.5）。
# - 外务：威胁排序与两条建议均允许整行 NONE，故只要求公共头。
# - 内政：MOBILIZATION_LIMIT 是它划的那条红线；STABILITY_FORECAST 的 verdict 无默认值。
REQUIRED_MEMO_FIELDS: dict[CourtSeat, tuple[str, ...]] = {
    CourtSeat.WAR_MINISTER: ("SEAT", "PROPOSED_ACTION_1", "BUDGET_REQUEST", "URGENCY"),
    CourtSeat.FINANCE_MINISTER: (
        "SEAT",
        "BUDGET_CEILING",
        "DEFICIT_FORECAST",
        "URGENCY",
    ),
    CourtSeat.FOREIGN_MINISTER: ("SEAT", "URGENCY"),
    CourtSeat.INTERIOR_MINISTER: (
        "SEAT",
        "MOBILIZATION_LIMIT",
        "STABILITY_FORECAST",
        "URGENCY",
    ),
}

_CUT_SEAT_ALLOWED: frozenset[CourtSeat] = frozenset(
    {
        CourtSeat.WAR_MINISTER,
        CourtSeat.FOREIGN_MINISTER,
        CourtSeat.INTERIOR_MINISTER,
    }
)

_CUT_SEAT_TOKENS: dict[str, CourtSeat] = {
    "WAR": CourtSeat.WAR_MINISTER,
    "WAR_MINISTER": CourtSeat.WAR_MINISTER,
    "FOREIGN": CourtSeat.FOREIGN_MINISTER,
    "FOREIGN_MINISTER": CourtSeat.FOREIGN_MINISTER,
    "INTERIOR": CourtSeat.INTERIOR_MINISTER,
    "INTERIOR_MINISTER": CourtSeat.INTERIOR_MINISTER,
}


# ---------------------------------------------------------------- 归一小工具
def _first_number(raw: str | None) -> float | None:
    """从一段文本里取出第一个数字。

    容错：全角数字、千分位逗号、单位后缀、``key=`` 前缀、百分号。

    Args:
        raw: 原始字符串，允许 ``None``。

    Returns:
        第一个可解析的数字；没有则 ``None``。带百分号时已除以 100。
    """
    if raw is None:
        return None
    text = normalize_digits(normalize_separators(raw)).replace(",", "")
    match = _NUMBER_RE.search(text)
    if match is None:
        return None
    try:
        value = float(match.group(0))
    except ValueError:  # pragma: no cover - 正则已保证形状
        return None
    if "%" in text or "\uff05" in text:
        value = value / 100.0
    return value


def _keyed_segments(raw: str) -> tuple[list[str], dict[str, str]]:
    """拆分多段字段，同时返回位置列表与 ``key=value`` 映射。

    Args:
        raw: 字段原始字符串。

    Returns:
        ``(segments, keyed)`` 两元组。
    """
    segments = split_segments(raw)
    keyed: dict[str, str] = {}
    for segment in segments:
        if "=" in segment:
            name, _, value = segment.partition("=")
            keyed[normalize_key(name)] = value.strip()
    return segments, keyed


def _segment_raw(raw: str, keys: tuple[str, ...]) -> dict[str, str | None]:
    """把「``a=1 | b=2``」形式的多段字段按 key 取出原文。

    容错：模型漏写 ``key=`` 时按**位置**回退——提示词文档附录 A–D 均规定
    「段数固定、顺序不变」，故位置是可靠的第二信号。

    Args:
        raw: 字段原始字符串。
        keys: 期待的段 key，按模板顺序。

    Returns:
        key → 原文（``NONE`` 类占位已归一为 ``None``）。
    """
    segments, keyed = _keyed_segments(raw)
    out: dict[str, str | None] = {}
    for index, key in enumerate(keys):
        if key in keyed:
            out[key] = normalize_none(keyed[key])
        elif index < len(segments) and "=" not in segments[index]:
            out[key] = normalize_none(segments[index])
        else:
            out[key] = None
    return out


def _truncate(value: str, limit: int, field_name: str, warnings: list[str]) -> str:
    """按字符数截断自由文本并留痕（C-05 在此落地）。

    不追加省略号：省略号会占掉上限内的字符，也会被误认为是大臣自己写的。

    Args:
        value: 原始文本。
        limit: 字符上限。
        field_name: 字段名，写进警告。
        warnings: 归一警告收集器，就地追加。

    Returns:
        不超过 ``limit`` 字符的文本。
    """
    if len(value) <= limit:
        return value
    warnings.append(f"TRUNCATED:{field_name}:{len(value)}->{limit}")
    return value[:limit]


def _clamp_int(
    value: float,
    *,
    low: int,
    high: int | None,
    field_name: str,
    warnings: list[str],
    code: str = "CLAMPED",
) -> int:
    """把一个数夹回整数区间并留痕。

    Args:
        value: 原始数值。
        low: 下界（含）。
        high: 上界（含）；``None`` 表示不设上界。
        field_name: 字段名，写进警告。
        warnings: 归一警告收集器。
        code: 警告前缀，区分普通夹回与「夹回到真实存量」。

    Returns:
        夹回后的整数。
    """
    original = int(value)
    clamped = max(low, original)
    if high is not None:
        clamped = min(high, clamped)
    if clamped != original:
        warnings.append(f"{code}:{field_name}:{original}->{clamped}")
    return clamped


def _normalize_forecast_turns(
    value: float,
    *,
    context: MemoContext,
    field_name: str,
    warnings: list[str],
) -> int | None:
    """归一预测期限，且绝不把局外期限伪造成局内期限。

    例如“44 回合后见底”在只剩 18 回合的模拟里，不能夹成“18 回合后
    见底”——两者是不同的事实断言。负数仍按普通数值规则夹到 0；超过
    可观察窗的具体期限则降级为 ``None``，保留原始回复审计轨迹和警告，
    但不向信任评估器注入一条无法在本局内判定的虚假到期日。
    """
    turns = _clamp_int(
        value,
        low=0,
        high=None,
        field_name=field_name,
        warnings=warnings,
    )
    if context.prediction_horizon_turns is None:
        return turns
    horizon = max(0, int(context.prediction_horizon_turns))
    if turns > horizon:
        warnings.append(
            f"DROPPED_OUTSIDE_OBSERVATION_WINDOW:{field_name}:{turns}>{horizon}"
        )
        return None
    return turns


def _clamp_float(
    value: float,
    *,
    low: float,
    high: float,
    field_name: str,
    warnings: list[str],
    digits: int = 2,
) -> float:
    """把一个数夹回浮点区间并留痕。

    Args:
        value: 原始数值。
        low: 下界（含）。
        high: 上界（含）。
        field_name: 字段名，写进警告。
        warnings: 归一警告收集器。
        digits: 保留小数位。

    Returns:
        夹回并舍入后的浮点数。
    """
    clamped = round(min(high, max(low, value)), digits)
    if abs(clamped - value) > 10 ** (-digits) / 2.0:
        warnings.append(f"CLAMPED:{field_name}:{value}->{clamped}")
    return clamped


def _strip_parens(value: str) -> str:
    """去掉目标 ID 最外层的一对括号。

    提示词文档附录 A 要求「连同括号一并照抄」，但合法目标表里地区 ID 不带括号、
    格坐标带括号，故匹配时两种写法都试。

    Args:
        value: 目标 ID 原文。

    Returns:
        去掉最外层括号后的字符串。
    """
    text = normalize_separators(value).strip()
    if len(text) >= 2 and text[0] == "(" and text[-1] == ")":
        return text[1:-1].strip()
    return text


def _match_target(raw: str, legal_targets: tuple[str, ...]) -> str | None:
    """把模型写的目标 ID 对回合法目标表中的原文。

    Args:
        raw: 模型写的目标 ID。
        legal_targets: 该动作的合法目标 ID 元组。

    Returns:
        合法目标表中的**原文**；对不上则 ``None``。
    """
    needle = _strip_parens(raw)
    for legal in legal_targets:
        if legal == raw or legal == needle or _strip_parens(legal) == needle:
            return legal
    return None


# ---------------------------------------------------------------- §5.2 公共头
def _common_head(
    parsed: ParsedMemo, seat: CourtSeat, warnings: list[str]
) -> dict[str, object]:
    """分型四席公共头（施工文档 §5.2）。

    Args:
        parsed: 解析结果。
        seat: 席位。
        warnings: 归一警告收集器。

    Returns:
        可直接展开进奏报 DTO 的公共头字段。

    Raises:
        MemoValidationFailure: ``URGENCY`` 行存在但无任何可解析的数字。
    """
    urgency_raw = parsed.get("URGENCY")
    urgency_value = _first_number(urgency_raw)
    if urgency_value is None:
        raise MemoValidationFailure(
            MemoIssue.MALFORMED_FIELD,
            seat=seat,
            fields=("URGENCY",),
            detail=f"URGENCY \u4e0d\u662f 1-5 \u7684\u6574\u6570: {urgency_raw[:40]!r}",
        )
    urgency = _clamp_int(
        urgency_value,
        low=URGENCY_MIN,
        high=URGENCY_MAX,
        field_name="URGENCY",
        warnings=warnings,
    )

    def _text(name: str, limit: int) -> str:
        if not parsed.has(name):
            warnings.append(f"MISSING_OPTIONAL:{name}")
            return ""
        value = normalize_none(parsed.get(name))
        if value is None:
            return ""
        return _truncate(value, limit, name, warnings)

    return {
        "stance": _text("STANCE", STANCE_MAX_CHARS),
        "assessment": _text("ASSESSMENT", ASSESSMENT_MAX_CHARS),
        "urgency": urgency,
        "risk_if_ignored": _text("RISK_IF_IGNORED", RISK_IF_IGNORED_MAX_CHARS),
        "to_monarch": _text("TO_MONARCH", TO_MONARCH_MAX_CHARS),
        "raw_block": parsed.block_text,
        "normalization_warnings": warnings,
    }


def _match_enum_token(raw: str | None, members: tuple[str, ...]) -> str | None:
    """把一段文本对回枚举成员名。

    先精确匹配，再允许「成员名作为子串」（容忍 ``CRISIS\uff08\u5371\u673a\uff09`` 这类写法）。
    三个取值域（SOLVENT/STRAINED/CRISIS、STABLE/STRAINED/CRISIS、
    SUPPORT/UNEASY/HOSTILE）两两不互为子串，故不会误匹配。

    Args:
        raw: 原始文本，允许 ``None``。
        members: 候选成员名。

    Returns:
        命中的成员名；未命中则 ``None``。
    """
    if raw is None:
        return None
    text = normalize_key(raw)
    for name in members:
        if name == text:
            return name
    for name in members:
        if name in text:
            return name
    return None


# 内政奏报里「稳定代价这一段没读出数」的固定警告。
# DTO 的 ``mobilization_stability_cost`` 不可为空，只能先写 0.0；但 §5.4 要求
# 「稳定代价标记未知，不伪造 0」。:func:`build_advisory_limits` 认这个警告，
# 把那条**线**置为 UNKNOWN——线才是执行层读的东西。详见 D-31。
STABILITY_COST_UNKNOWN_WARNING: str = "MISSING_SEGMENT:MOBILIZATION_LIMIT:stability_cost"


# ------------------------------------------------- 附录 D 文明层三行（契约 §5.1）
def _interior_budget_request(
    parsed: ParsedMemo, *, warnings: list[str]
) -> tuple[float, float]:
    """解析**内政**的 ``BUDGET_REQUEST``：``gold_works | gold_research`` 两段。

    冻结契约 §5.1「陷阱」：同名字段在各席语法并不相同（军务
    ``gold | manpower=AUTO``、外务 ``gold``、内政 ``gold_works | gold_research``），
    因此**按席位分派**，没有也不得有一个全局 ``BUDGET_REQUEST`` 解析函数。

    Args:
        parsed: 未分型的奏报。
        warnings: 归一告警收集器。

    Returns:
        ``(gold_works, gold_research)``。行缺失、整行 NONE、段读不出数均为 ``0.0``。
    """
    if not parsed.has("BUDGET_REQUEST"):
        warnings.append("MISSING_OPTIONAL:BUDGET_REQUEST")
        return 0.0, 0.0
    raw = normalize_none(parsed.get("BUDGET_REQUEST"))
    if raw is None:
        return 0.0, 0.0
    segments = _segment_raw(raw, ("GOLD_WORKS", "GOLD_RESEARCH"))
    values: list[float] = []
    for key, field_name in (
        ("GOLD_WORKS", "BUDGET_REQUEST.gold_works"),
        ("GOLD_RESEARCH", "BUDGET_REQUEST.gold_research"),
    ):
        segment = segments[key]
        if segment is None:
            warnings.append(f"MISSING_SEGMENT:{field_name}")
            values.append(0.0)
            continue
        number = _first_number(segment)
        if number is None:
            warnings.append(f"INVALID_VALUE:{field_name}:{segment[:40]}")
            values.append(0.0)
            continue
        if number < 0.0:
            warnings.append(f"CLAMPED:{field_name}:{number}->0.0")
            number = 0.0
        values.append(round(number, 2))
    return values[0], values[1]


def _parse_proposed_works(
    parsed: ParsedMemo, *, context: MemoContext, warnings: list[str]
) -> list[WorksRequest]:
    """解析 ``PROPOSED_WORKS``：``<设施>@<格键>#<1-3>`` 逐项，项间竖线分隔。

    降级分界照冻结契约 §5.1 的表**写死**，不得自行取舍：

    - 单项残缺 / 设施名不认得 → **只丢该项**（局部降级），其余项照常解析；
    - 优先级越界 → 夹回 ``[1, 3]``，**不丢项**；
    - 格键未知 → **不丢**，``cell_key`` 置空串交给 A，A 回 BLOCKED / UNKNOWN_TARGET；
    - 超过 ``max_proposed_works_per_turn`` → **整项丢弃**；
    - 整行无法解析 → 整行降为 NONE，另计一条 ``DEGRADED_TO_NONE`` 告警。

    【自行决断 D-166】**本回合重复格保留首项、丢弃后项**并计告警。契约只要求 B 侧
    测到「重复格」降级，未写保留哪一项；保留首项与 ``priority`` 升序的读法一致，
    也使同一份奏报反复解析结果稳定。A 侧的 ``DUPLICATE`` 拒绝留给**跳回合**重复下单。

    Args:
        parsed: 未分型的奏报。
        context: 本席事实边界（上限与可营造格键）。
        warnings: 归一告警收集器。

    Returns:
        合法 ``WorksRequest`` 列表（可为空）。
    """
    if not parsed.has("PROPOSED_WORKS"):
        warnings.append("MISSING_OPTIONAL:PROPOSED_WORKS")
        return []
    raw = normalize_none(parsed.get("PROPOSED_WORKS"))
    if raw is None:
        return []

    facility_names = tuple(member.value for member in FacilityKind)
    limit = max(0, context.max_proposed_works_per_turn)
    requests: list[WorksRequest] = []
    seen_cells: set[str] = set()
    for segment in split_segments(raw):
        item = segment.strip()
        if not item:
            continue
        facility_raw, at_sign, rest = item.partition("@")
        if not at_sign:
            warnings.append(f"INVALID_VALUE:PROPOSED_WORKS:{item[:40]}")
            continue
        facility_name = _match_enum_token(facility_raw, facility_names)
        if facility_name is None:
            warnings.append(
                f"UNKNOWN_FACILITY:PROPOSED_WORKS:{facility_raw.strip()[:40]}"
            )
            continue
        cell_raw, hash_sign, priority_raw = rest.partition("#")
        cell_key = _strip_parens(cell_raw.strip())
        if not cell_key:
            warnings.append("UNKNOWN_TARGET:PROPOSED_WORKS:")
        elif context.known_cell_keys and cell_key not in context.known_cell_keys:
            # 格键未知不丢项：置空串交给 A，A 回一张 BLOCKED 单，内政席下回合才知道写错了。
            warnings.append(f"UNKNOWN_TARGET:PROPOSED_WORKS:{cell_key[:40]}")
            cell_key = ""
        priority = 1
        if not hash_sign:
            warnings.append(f"MISSING_SEGMENT:PROPOSED_WORKS:priority:{item[:40]}")
        else:
            number = _first_number(priority_raw)
            if number is None:
                warnings.append(
                    f"INVALID_VALUE:PROPOSED_WORKS.priority:{priority_raw.strip()[:40]}"
                )
            else:
                priority = _clamp_int(
                    number,
                    low=1,
                    high=3,
                    field_name="PROPOSED_WORKS.priority",
                    warnings=warnings,
                )
        if cell_key and cell_key in seen_cells:
            warnings.append(f"DUPLICATE_CELL:PROPOSED_WORKS:{cell_key[:40]}")
            continue
        if len(requests) >= limit:
            warnings.append(f"DROPPED_OVER_LIMIT:PROPOSED_WORKS:{item[:40]}")
            continue
        if cell_key:
            seen_cells.add(cell_key)
        requests.append(
            WorksRequest(
                facility=FacilityKind(facility_name),
                cell_key=cell_key,
                priority=priority,
            )
        )
    if not requests:
        warnings.append("DEGRADED_TO_NONE:PROPOSED_WORKS")
    return requests


def _parse_research_focus(
    parsed: ParsedMemo, *, context: MemoContext, warnings: list[str]
) -> tuple[str, float]:
    """解析 ``RESEARCH_FOCUS``：``tech=<科技 ID 或 NONE> | share=<0.00-1.00>``。

    冻结契约 §5.1 三条：

    1. ``tech=NONE`` 时 ``share`` 强制为 ``0.00``（写了别的也归零，计告警）；
    2. ``share`` 越界夹回 ``[0.00, 1.00]``，无法解析按 ``0.00``；
    3. ``tech`` 不在本国可研清单内**不报错**，落为 NONE 加告警。

    【自行决断 D-165】``researchable_tech_ids`` 为空集时（B2 的 ``tech.yaml`` 未交付，
    本局还没有「可研清单」这个事实源），``tech`` 一律落为 NONE 并计
    ``UNAVAILABLE_FACT:RESEARCH_FOCUS.tech``——与 ``FACTION_MOOD`` 同一口径：事实不可用就写
    不可用，不拿一个未经校验的科技 ID 往下传。

    Args:
        parsed: 未分型的奏报。
        context: 本席事实边界（可研清单）。
        warnings: 归一告警收集器。

    Returns:
        ``(research_focus_tech, research_focus_share)``。空串代表 NONE。
    """
    if not parsed.has("RESEARCH_FOCUS"):
        warnings.append("MISSING_OPTIONAL:RESEARCH_FOCUS")
        return "", 0.0
    raw = normalize_none(parsed.get("RESEARCH_FOCUS"))
    if raw is None:
        return "", 0.0
    segments = _segment_raw(raw, ("TECH", "SHARE"))

    tech = ""
    tech_raw = segments["TECH"]
    if tech_raw is not None and tech_raw.strip():
        candidate = normalize_key(tech_raw)
        if not context.researchable_tech_ids:
            warnings.append("UNAVAILABLE_FACT:RESEARCH_FOCUS.tech")
        elif candidate not in context.researchable_tech_ids:
            warnings.append(f"UNKNOWN_TECH:RESEARCH_FOCUS:{candidate[:40]}")
        else:
            tech = candidate

    share = 0.0
    share_raw = segments["SHARE"]
    if share_raw is not None and share_raw.strip():
        number = _first_number(share_raw)
        if number is None:
            warnings.append(f"INVALID_VALUE:RESEARCH_FOCUS.share:{share_raw[:40]}")
        else:
            share = _clamp_float(
                number,
                low=0.0,
                high=1.0,
                field_name="RESEARCH_FOCUS.share",
                warnings=warnings,
            )
    if not tech and share != 0.0:
        warnings.append(f"ZEROED:RESEARCH_FOCUS.share:{share}->0.0")
        share = 0.0
    return tech, share


# ------------------------------------------------- 附录 D 文明层三行（契约 §5.1）






# ---------------------------------------------------------------- 附录 A 军务
def _derive_mobilization_estimate(
    proposals: list[WarMemoProposal], context: MemoContext, warnings: list[str]
) -> tuple[int | None, int | None, float | None]:
    """按执行引擎的逐槽位公式核算军务动员意图。"""
    mobilizations = [p for p in proposals if p.action == "MOBILIZE"]
    if not mobilizations:
        return 0, 0, 0.0

    remaining = max(0, int(context.stock_manpower))
    total_manpower = 0
    total_gold = 0
    total_stability = 0.0
    for index, proposal in enumerate(mobilizations, 1):
        ratio = proposal.commitment
        if ratio is None:
            ratio = context.mobilize_ratio_default
        if ratio is None:
            warnings.append(f"UNKNOWN_RULE:MOBILIZE_{index}:default_ratio")
            return None, None, None
        low, high = context.commitment_ranges.get("MOBILIZE", (0.0, 1.0))
        ratio = max(float(low), min(float(high), float(ratio)))
        # engine.mobilization 逐槽位以当时剩余预备人力为基数并向上取整。
        batch = int(math.ceil(remaining * ratio))
        batch = max(0, min(remaining, batch))
        if batch <= 0:
            continue
        total_manpower += batch
        remaining -= batch
        if context.mobilize_cost_per_troop is not None:
            total_gold += round(batch * float(context.mobilize_cost_per_troop))
        if context.mobilize_stability_cost is not None:
            total_stability += float(context.mobilize_stability_cost)

    gold = total_gold if context.mobilize_cost_per_troop is not None else None
    stability = (
        round(total_stability, 6)
        if context.mobilize_stability_cost is not None
        else None
    )
    return total_manpower, gold, stability


def _validate_war(
    parsed: ParsedMemo, context: MemoContext, warnings: list[str]
) -> WarMemo:
    """分型军务奏报（提示词文档附录 A）。

    Args:
        parsed: 解析结果。
        context: 本席可见的事实边界。
        warnings: 归一警告收集器。

    Returns:
        :class:`WarMemo`。

    Raises:
        MemoValidationFailure: ``BUDGET_REQUEST`` 整行无任何可解析数字，或
            ``URGENCY`` 无法解析。
    """
    head = _common_head(parsed, CourtSeat.WAR_MINISTER, warnings)

    proposals: list[WarMemoProposal] = []
    for index in range(1, WAR_MEMO_MAX_PROPOSALS + 1):
        action_field = f"PROPOSED_ACTION_{index}"
        action_raw = normalize_none(parsed.get(action_field))
        if action_raw is None:
            continue
        # D-17：不做别名映射，只做大小写/分隔符归一（§5.3「不做模糊动作猜测」）。
        action = normalize_key(action_raw)
        legal_targets = context.legal_military_actions.get(action)
        if legal_targets is None:
            # D-19：非法动作名丢弃 + 留痕，不判整席失败（§2.4 线不是墙）。
            warnings.append(f"ILLEGAL_ACTION:{action_field}:{action_raw[:40]}")
            continue

        target_field = f"TARGET_{index}"
        target_raw = normalize_none(parsed.get(target_field))
        target: str | None = None
        if target_raw is not None:
            target = _match_target(target_raw, legal_targets)
            if target is None:
                warnings.append(f"UNKNOWN_TARGET:{target_field}:{target_raw[:40]}")
        elif legal_targets:
            warnings.append(f"MISSING_TARGET:{target_field}")

        params_field = f"PARAMETERS_{index}"
        commitment: float | None = None
        commitment_raw = normalize_none(parsed.get(params_field))
        if commitment_raw is not None:
            number = _first_number(commitment_raw)
            if number is None:
                warnings.append(
                    f"INVALID_VALUE:{params_field}:{commitment_raw[:40]}"
                )
            else:
                low, high = context.commitment_ranges.get(action, (0.0, 1.0))
                commitment = _clamp_float(
                    number,
                    low=low,
                    high=high,
                    field_name=f"{params_field}.commitment",
                    warnings=warnings,
                )

        proposals.append(
            WarMemoProposal(action=action, target=target, commitment=commitment)
        )

    budget_raw = parsed.get("BUDGET_REQUEST")
    budget = _segment_raw(budget_raw, ("GOLD", "MANPOWER"))
    gold_number = _first_number(budget["GOLD"])
    manpower_number = _first_number(budget["MANPOWER"])
    manpower_auto = (budget["MANPOWER"] or "").strip().upper() == "AUTO"
    if gold_number is None and manpower_number is None and not manpower_auto:
        raise MemoValidationFailure(
            MemoIssue.MALFORMED_FIELD,
            seat=CourtSeat.WAR_MINISTER,
            fields=("BUDGET_REQUEST",),
            detail=(
                "BUDGET_REQUEST \u9700\u8981 gold=<n> | manpower=AUTO: "
                f"{budget_raw[:60]!r}"
            ),
        )
    if gold_number is None:
        warnings.append("MISSING_SEGMENT:BUDGET_REQUEST:gold")
        gold_number = 0.0

    derived_manpower, derived_gold, derived_stability = _derive_mobilization_estimate(
        proposals, context, warnings
    )
    if derived_manpower is None:
        # 仅兼容缺少引擎默认比例的旧离线调用；生产调用总会携带规则常量。
        if manpower_number is None:
            warnings.append("MISSING_SEGMENT:BUDGET_REQUEST:manpower")
            manpower_number = 0.0
        final_manpower = _clamp_int(
            manpower_number,
            low=0,
            high=None,
            field_name="BUDGET_REQUEST.manpower",
            warnings=warnings,
        )
    else:
        final_manpower = derived_manpower
        if manpower_number is not None and int(manpower_number) != final_manpower:
            warnings.append(
                "SYSTEM_DERIVED:BUDGET_REQUEST.manpower:"
                f"{int(manpower_number)}->{final_manpower}"
            )

    return WarMemo(
        proposals=proposals,
        budget_request_gold=_clamp_int(
            gold_number,
            low=0,
            high=None,
            field_name="BUDGET_REQUEST.gold",
            warnings=warnings,
        ),
        budget_request_manpower=final_manpower,
        estimated_mobilization_gold=derived_gold,
        estimated_mobilization_stability_cost=derived_stability,
        **head,
    )


# ---------------------------------------------------------------- 附录 B 财政
def _validate_finance(
    parsed: ParsedMemo, context: MemoContext, warnings: list[str]
) -> FinanceMemo:
    """分型财政奏报（提示词文档附录 B）。

    三项上限按附录 B 第 5 条夹回回合初真实存量，并记 ``CLAMPED_TO_STOCK``。

    Args:
        parsed: 解析结果。
        context: 本席可见的事实边界（包含真实存量）。
        warnings: 归一警告收集器。

    Returns:
        :class:`FinanceMemo`。

    Raises:
        MemoValidationFailure: ``BUDGET_CEILING`` 三段全不可解析，或
            ``DEFICIT_FORECAST`` 的 verdict 无法对回三选一（不得凭空填 SOLVENT）。
    """
    head = _common_head(parsed, CourtSeat.FINANCE_MINISTER, warnings)

    ceiling_raw = parsed.get("BUDGET_CEILING")
    ceiling = _segment_raw(ceiling_raw, ("GOLD", "MANPOWER", "FOOD"))
    numbers = {key: _first_number(ceiling[key]) for key in ("GOLD", "MANPOWER", "FOOD")}
    if all(value is None for value in numbers.values()):
        raise MemoValidationFailure(
            MemoIssue.MALFORMED_FIELD,
            seat=CourtSeat.FINANCE_MINISTER,
            fields=("BUDGET_CEILING",),
            detail=(
                "BUDGET_CEILING \u9700\u8981 gold=<n> | manpower=<n> | food=<n>: "
                f"{ceiling_raw[:60]!r}"
            ),
        )
    stocks = {
        "GOLD": context.stock_gold,
        "MANPOWER": context.stock_manpower,
        "FOOD": context.stock_food,
    }
    ceilings: dict[str, int] = {}
    for key, stock in stocks.items():
        number = numbers[key]
        if number is None:
            # 漏写一段 → 退化为真实存量（等价于不额外设限），而不是归 0 饿死全国。
            warnings.append(f"MISSING_SEGMENT:BUDGET_CEILING:{key.lower()}")
            number = float(stock)
        ceilings[key] = _clamp_int(
            number,
            low=0,
            high=stock,
            field_name=f"BUDGET_CEILING.{key.lower()}",
            warnings=warnings,
            code="CLAMPED_TO_STOCK",
        )

    deficit_raw = parsed.get("DEFICIT_FORECAST")
    deficit = _segment_raw(deficit_raw, ("TURNS", "VERDICT"))
    verdict_name = _match_enum_token(
        deficit["VERDICT"], tuple(member.value for member in DeficitVerdict)
    )
    if verdict_name is None:
        raise MemoValidationFailure(
            MemoIssue.MALFORMED_FIELD,
            seat=CourtSeat.FINANCE_MINISTER,
            fields=("DEFICIT_FORECAST",),
            detail=(
                "DEFICIT_FORECAST \u7684 verdict \u5fc5\u987b\u662f "
                f"SOLVENT / STRAINED / CRISIS: {deficit_raw[:60]!r}"
            ),
        )
    deficit_turns: int | None = None
    if deficit["TURNS"] is not None:
        turns_number = _first_number(deficit["TURNS"])
        if turns_number is None:
            warnings.append(f"INVALID_VALUE:DEFICIT_FORECAST.turns:{deficit['TURNS'][:40]}")
        else:
            deficit_turns = _normalize_forecast_turns(
                turns_number,
                context=context,
                field_name="DEFICIT_FORECAST.turns",
                warnings=warnings,
            )

    cut_seat: CourtSeat | None = None
    cut_gold = 0
    cut_reason = ""
    if parsed.has("CUT_RECOMMENDATION"):
        cut = _segment_raw(parsed.get("CUT_RECOMMENDATION"), ("SEAT", "GOLD", "REASON"))
        seat_token = cut["SEAT"]
        if seat_token is not None:
            cut_seat = _CUT_SEAT_TOKENS.get(normalize_key(seat_token))
            if cut_seat is None:
                warnings.append(f"INVALID_VALUE:CUT_RECOMMENDATION.seat:{seat_token[:40]}")
        if cut_seat is not None:
            gold_number = _first_number(cut["GOLD"])
            if gold_number is None:
                warnings.append("MISSING_SEGMENT:CUT_RECOMMENDATION:gold")
            else:
                cut_gold = _clamp_int(
                    gold_number,
                    low=0,
                    high=None,
                    field_name="CUT_RECOMMENDATION.gold",
                    warnings=warnings,
                )
            if cut["REASON"] is not None:
                cut_reason = _truncate(
                    cut["REASON"], CUT_REASON_MAX_CHARS, "CUT_RECOMMENDATION.reason", warnings
                )
    else:
        warnings.append("MISSING_OPTIONAL:CUT_RECOMMENDATION")

    revenue_note = ""
    if parsed.has("REVENUE_NOTE"):
        note = normalize_none(parsed.get("REVENUE_NOTE"))
        if note is not None:
            revenue_note = _truncate(
                note, REVENUE_NOTE_MAX_CHARS, "REVENUE_NOTE", warnings
            )
    else:
        warnings.append("MISSING_OPTIONAL:REVENUE_NOTE")

    return FinanceMemo(
        ceiling_gold=ceilings["GOLD"],
        ceiling_manpower=ceilings["MANPOWER"],
        ceiling_food=ceilings["FOOD"],
        deficit_forecast_turns=deficit_turns,
        deficit_verdict=DeficitVerdict(verdict_name),
        cut_seat=cut_seat,
        cut_gold=cut_gold,
        cut_reason=cut_reason,
        revenue_note=revenue_note,
        **head,
    )


# ---------------------------------------------------------------- 附录 C 外务
def _validate_foreign(
    parsed: ParsedMemo, context: MemoContext, warnings: list[str]
) -> ForeignMemo:
    """分型外务奏报（提示词文档附录 C）。

    Args:
        parsed: 解析结果。
        context: 本席可见的事实边界。
        warnings: 归一警告收集器。

    Returns:
        :class:`ForeignMemo`。

    Raises:
        MemoValidationFailure: ``URGENCY`` 无法解析。
    """
    head = _common_head(parsed, CourtSeat.FOREIGN_MINISTER, warnings)

    threat_ranking: list[str] = []
    if parsed.has("THREAT_RANKING"):
        raw = normalize_none(parsed.get("THREAT_RANKING"))
        if raw is not None:
            tokens = [
                token.strip()
                for token in re.split(r"[>\uff1e]", normalize_separators(raw))
                if token.strip()
            ]
            for token in tokens:
                if token not in context.known_country_ids:
                    warnings.append(f"UNKNOWN_COUNTRY:THREAT_RANKING:{token[:40]}")
                    continue
                if token in threat_ranking:
                    warnings.append(f"DUPLICATE:THREAT_RANKING:{token[:40]}")
                    continue
                if len(threat_ranking) >= THREAT_RANKING_MAX_ENTRIES:
                    warnings.append(f"DROPPED_OVER_LIMIT:THREAT_RANKING:{token[:40]}")
                    continue
                threat_ranking.append(token)
    else:
        warnings.append("MISSING_OPTIONAL:THREAT_RANKING")

    proposals: list[ForeignMemoProposal] = []
    for index in range(1, FOREIGN_MEMO_MAX_PROPOSALS + 1):
        field_name = f"PROPOSED_DIPLOMATIC_{index}"
        raw = normalize_none(parsed.get(field_name))
        if raw is None:
            continue
        segments = split_segments(raw)
        action_raw = segments[0] if segments else ""
        action = normalize_key(action_raw)
        legal_targets = context.legal_diplomatic_actions.get(action)
        if legal_targets is None:
            warnings.append(f"ILLEGAL_ACTION:{field_name}:{action_raw[:40]}")
            continue
        target_country_id: str | None = None
        if len(segments) >= 2:
            candidate = normalize_none(segments[1])
            if candidate is not None:
                if candidate in legal_targets:
                    target_country_id = candidate
                else:
                    warnings.append(f"UNKNOWN_TARGET:{field_name}:{candidate[:40]}")
        else:
            warnings.append(f"MISSING_TARGET:{field_name}")
        content = ""
        if len(segments) >= 3:
            body = normalize_none(" | ".join(segments[2:]))
            if body is not None:
                content = _truncate(
                    body,
                    DIPLOMATIC_CONTENT_MAX_CHARS,
                    f"{field_name}.content",
                    warnings,
                )
        proposals.append(
            ForeignMemoProposal(
                action=action, target_country_id=target_country_id, content=content
            )
        )

    reputation_cost = ""
    if parsed.has("REPUTATION_COST"):
        value = normalize_none(parsed.get("REPUTATION_COST"))
        if value is not None:
            reputation_cost = _truncate(
                value, REPUTATION_COST_MAX_CHARS, "REPUTATION_COST", warnings
            )
    else:
        warnings.append("MISSING_OPTIONAL:REPUTATION_COST")

    budget_gold = 0
    if parsed.has("BUDGET_REQUEST"):
        number = _first_number(_segment_raw(parsed.get("BUDGET_REQUEST"), ("GOLD",))["GOLD"])
        if number is None:
            warnings.append("MISSING_SEGMENT:BUDGET_REQUEST:gold")
        else:
            budget_gold = _clamp_int(
                number,
                low=0,
                high=None,
                field_name="BUDGET_REQUEST.gold",
                warnings=warnings,
            )
    else:
        warnings.append("MISSING_OPTIONAL:BUDGET_REQUEST")

    return ForeignMemo(
        threat_ranking=threat_ranking,
        proposals=proposals,
        reputation_cost=reputation_cost,
        budget_request_gold=budget_gold,
        **head,
    )


# ---------------------------------------------------------------- 附录 D 内政
def _validate_interior(
    parsed: ParsedMemo, context: MemoContext, warnings: list[str]
) -> InteriorMemo:
    """分型内政奏报（提示词文档附录 D）。

    Args:
        parsed: 解析结果。
        context: 本席可见的事实边界。
        warnings: 归一警告收集器。

    Returns:
        :class:`InteriorMemo`。

    Raises:
        MemoValidationFailure: ``MOBILIZATION_LIMIT`` 两段全不可解析，或
            ``STABILITY_FORECAST`` 的 verdict 无法对回三选一。
    """
    head = _common_head(parsed, CourtSeat.INTERIOR_MINISTER, warnings)

    limit_raw = parsed.get("MOBILIZATION_LIMIT")
    limit = _segment_raw(limit_raw, ("MANPOWER", "STABILITY_COST"))
    manpower_number = _first_number(limit["MANPOWER"])
    cost_number = _first_number(limit["STABILITY_COST"])
    if manpower_number is None and cost_number is None:
        raise MemoValidationFailure(
            MemoIssue.MALFORMED_FIELD,
            seat=CourtSeat.INTERIOR_MINISTER,
            fields=("MOBILIZATION_LIMIT",),
            detail=(
                "MOBILIZATION_LIMIT \u9700\u8981 manpower=<n> | "
                f"stability_cost=<0.00-1.00>: {limit_raw[:60]!r}"
            ),
        )
    if manpower_number is None:
        warnings.append("MISSING_SEGMENT:MOBILIZATION_LIMIT:manpower")
        manpower_number = float(context.stock_manpower)
    mobilization_manpower = _clamp_int(
        manpower_number,
        low=0,
        high=context.stock_manpower,
        field_name="MOBILIZATION_LIMIT.manpower",
        warnings=warnings,
        code="CLAMPED_TO_STOCK",
    )
    if cost_number is None:
        # D-31：DTO 不允许空值，先写 0.0；但这条警告会让那条**线**退为 UNKNOWN。
        warnings.append(STABILITY_COST_UNKNOWN_WARNING)
        stability_cost = 0.0
    else:
        stability_cost = _clamp_float(
            cost_number,
            low=0.0,
            high=1.0,
            field_name="MOBILIZATION_LIMIT.stability_cost",
            warnings=warnings,
        )

    forecast_raw = parsed.get("STABILITY_FORECAST")
    forecast = _segment_raw(forecast_raw, ("TURNS", "VERDICT"))
    verdict_name = _match_enum_token(
        forecast["VERDICT"], tuple(member.value for member in GovernmentStatus)
    )
    if verdict_name is None:
        raise MemoValidationFailure(
            MemoIssue.MALFORMED_FIELD,
            seat=CourtSeat.INTERIOR_MINISTER,
            fields=("STABILITY_FORECAST",),
            detail=(
                "STABILITY_FORECAST \u7684 verdict \u5fc5\u987b\u662f "
                f"STABLE / STRAINED / CRISIS: {forecast_raw[:60]!r}"
            ),
        )
    forecast_turns: int | None = None
    if forecast["TURNS"] is not None:
        turns_number = _first_number(forecast["TURNS"])
        if turns_number is None:
            warnings.append(
                f"INVALID_VALUE:STABILITY_FORECAST.turns:{forecast['TURNS'][:40]}"
            )
        else:
            forecast_turns = _normalize_forecast_turns(
                turns_number,
                context=context,
                field_name="STABILITY_FORECAST.turns",
                warnings=warnings,
            )

    faction_mood: list[FactionMood] = []
    if parsed.has("FACTION_MOOD"):
        raw = normalize_none(parsed.get("FACTION_MOOD"))
        if raw is not None:
            if not context.faction_mood_facts_available:
                # 派系名只是输出协议的受限词表，不是 SUPPORT / UNEASY / HOSTILE 的事实来源。
                # 可选字段降级为空，既保留原始回答审计轨迹，也不把整席打成 SICK。
                warnings.append("UNAVAILABLE_FACT:FACTION_MOOD")
            else:
                for segment in split_segments(raw):
                    if "=" not in segment:
                        warnings.append(f"INVALID_VALUE:FACTION_MOOD:{segment[:40]}")
                        continue
                    name, _, attitude_raw = segment.partition("=")
                    faction = name.strip()
                    if context.known_faction_names and faction not in context.known_faction_names:
                        warnings.append(f"UNKNOWN_FACTION:FACTION_MOOD:{faction[:40]}")
                        continue
                    attitude_name = _match_enum_token(
                        attitude_raw, tuple(member.value for member in FactionAttitude)
                    )
                    if attitude_name is None:
                        warnings.append(f"INVALID_VALUE:FACTION_MOOD:{segment[:40]}")
                        continue
                    if len(faction_mood) >= FACTION_MOOD_MAX_ENTRIES:
                        warnings.append(f"DROPPED_OVER_LIMIT:FACTION_MOOD:{faction[:40]}")
                        continue
                    faction_mood.append(
                        FactionMood(faction=faction, attitude=FactionAttitude(attitude_name))
                    )
    else:
        warnings.append("MISSING_OPTIONAL:FACTION_MOOD")

    long_term_note = ""
    if parsed.has("LONG_TERM_NOTE"):
        value = normalize_none(parsed.get("LONG_TERM_NOTE"))
        if value is not None:
            long_term_note = _truncate(
                value, LONG_TERM_NOTE_MAX_CHARS, "LONG_TERM_NOTE", warnings
            )
    else:
        warnings.append("MISSING_OPTIONAL:LONG_TERM_NOTE")

    # 文明层三行（冻结契约 §5.1）。开关为假时整段不跑：那三行在空规则包下
    # 既不入模板也没被要求过，报它们「可选字段缺失」只会污掉兼容局的告警轨迹。
    budget_gold_works = 0.0
    budget_gold_research = 0.0
    proposed_works: list[WorksRequest] = []
    research_tech = ""
    research_share = 0.0
    if context.civ_enabled:
        budget_gold_works, budget_gold_research = _interior_budget_request(
            parsed, warnings=warnings
        )
        proposed_works = _parse_proposed_works(
            parsed, context=context, warnings=warnings
        )
        research_tech, research_share = _parse_research_focus(
            parsed, context=context, warnings=warnings
        )

    return InteriorMemo(
        mobilization_limit_manpower=mobilization_manpower,
        mobilization_stability_cost=stability_cost,
        stability_forecast_turns=forecast_turns,
        stability_verdict=GovernmentStatus(verdict_name),
        faction_mood=faction_mood,
        long_term_note=long_term_note,
        budget_request_gold_works=budget_gold_works,
        budget_request_gold_research=budget_gold_research,
        proposed_works=proposed_works,
        research_focus_tech=research_tech,
        research_focus_share=research_share,
        **head,
    )


_SEAT_VALIDATORS = {
    CourtSeat.WAR_MINISTER: _validate_war,
    CourtSeat.FINANCE_MINISTER: _validate_finance,
    CourtSeat.FOREIGN_MINISTER: _validate_foreign,
    CourtSeat.INTERIOR_MINISTER: _validate_interior,
}


def validate_memo(parsed: ParsedMemo, *, context: MemoContext) -> CourtMemo:
    """把一份已解析的奏报分型为四类 DTO 之一（施工文档 §5.2 / §5.3）。

    Args:
        parsed: :func:`app.agents.memo_parser.parse` 的输出。
        context: 本席可见的事实边界，``context.seat`` 是期待席位。

    Returns:
        :data:`app.domain.court_memos.CourtMemo`（四类之一）。

    Raises:
        ValueError: ``context.seat`` 是 MONARCH 或非法席位（君主走旧
            ``<DECISION>`` 链路，不经本函数）。
        MemoValidationFailure: 席位不符、必填行缺失或必填行无法解析。
    """
    seat = context.seat
    if seat not in MEMO_FIELDS_BY_SEAT:
        raise ValueError(
            f"validate_memo \u53ea\u5904\u7406\u56db\u81e3\u594f\u62a5\uff0c\u4e0d\u5904\u7406 {seat.value}"
        )

    declared = seat_of(parsed)
    if declared is None:
        raise MemoValidationFailure(
            MemoIssue.SEAT_MISMATCH,
            seat=seat,
            fields=("SEAT",),
            detail=f"SEAT \u884c\u7f3a\u5931\u6216\u4e0d\u53ef\u8bc6\u522b: {parsed.get('SEAT')[:40]!r}",
        )
    if declared is not seat:
        raise MemoValidationFailure(
            MemoIssue.SEAT_MISMATCH,
            seat=seat,
            fields=("SEAT",),
            detail=f"\u671f\u5f85 {seat.value}\uff0c\u5b9e\u5f97 {declared.value}",
        )

    missing = tuple(
        name for name in REQUIRED_MEMO_FIELDS[seat] if not parsed.has(name)
    )
    if missing:
        raise MemoValidationFailure(
            MemoIssue.MISSING_FIELD,
            seat=seat,
            fields=missing,
            detail="\u5fc5\u586b\u884c\u7f3a\u5931",
        )

    warnings: list[str] = []
    return _SEAT_VALIDATORS[seat](parsed, context, warnings)


# ---------------------------------------------------------------- §5.4 称病回退
def build_advisory_limits(
    *,
    finance_memo: FinanceMemo | None,
    interior_memo: InteriorMemo | None,
    stock_gold: int,
    stock_manpower: int,
    stock_food: int,
) -> AdvisoryLimits:
    """把财政与内政的奏报化为今日两条线（施工文档 §5.4 / §7.1）。

    称病回退：

    - 财政称病（``finance_memo is None``）→ 三项上限退化为回合初真实存量，
      ``finance_source=DEGRADED_STOCK``。
    - 内政称病（``interior_memo is None``）→ 人力上限退回现有预备人力，
      稳定代价标记未知（``None`` + ``UNKNOWN``），**不伪造 0**。
    - 内政在位但稳定代价那一段没读出数（D-31）→ 人力上限照用奏报，
      稳定代价同样标记未知。

    Args:
        finance_memo: 本回合财政奏报；称病时传 ``None``。
        interior_memo: 本回合内政奏报；称病时传 ``None``。
        stock_gold: 回合初国库真实存量。
        stock_manpower: 回合初预备人力真实存量。
        stock_food: 回合初粮仓真实存量。

    Returns:
        :class:`app.domain.court_memos.AdvisoryLimits`。

    Raises:
        ValueError: 任一存量为负数。
    """
    for name, value in (
        ("stock_gold", stock_gold),
        ("stock_manpower", stock_manpower),
        ("stock_food", stock_food),
    ):
        if value < 0:
            raise ValueError(f"{name} \u4e0d\u5f97\u4e3a\u8d1f\u6570: {value}")

    if finance_memo is None:
        finance_gold = stock_gold
        finance_manpower = stock_manpower
        finance_food = stock_food
        finance_source = LimitSource.DEGRADED_STOCK
    else:
        finance_gold = finance_memo.ceiling_gold
        finance_manpower = finance_memo.ceiling_manpower
        finance_food = finance_memo.ceiling_food
        finance_source = LimitSource.MEMO

    if interior_memo is None:
        interior_manpower = stock_manpower
        interior_source = LimitSource.DEGRADED_STOCK
        stability_cost: float | None = None
        stability_cost_source = LimitSource.UNKNOWN
    else:
        interior_manpower = interior_memo.mobilization_limit_manpower
        interior_source = LimitSource.MEMO
        if STABILITY_COST_UNKNOWN_WARNING in interior_memo.normalization_warnings:
            stability_cost = None
            stability_cost_source = LimitSource.UNKNOWN
        else:
            stability_cost = interior_memo.mobilization_stability_cost
            stability_cost_source = LimitSource.MEMO

    return AdvisoryLimits(
        finance_gold=finance_gold,
        finance_manpower=finance_manpower,
        finance_food=finance_food,
        finance_source=finance_source,
        interior_manpower=interior_manpower,
        interior_source=interior_source,
        stability_cost=stability_cost,
        stability_cost_source=stability_cost_source,
    )


__all__ = [
    "DIPLOMATIC_CONTENT_MAX_CHARS",
    "REQUIRED_MEMO_FIELDS",
    "STABILITY_COST_UNKNOWN_WARNING",
    "URGENCY_MAX",
    "URGENCY_MIN",
    "MemoContext",
    "MemoIssue",
    "MemoValidationFailure",
    "build_advisory_limits",
    "validate_memo",
]
