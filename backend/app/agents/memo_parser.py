"""<MEMO> 块提取与归一（施工文档 §5.3 第一条）。

职责边界（**只做这三件事**）：

1. 取**最后一个完整** ``<MEMO>`` 块；块外文字一律忽略。
2. 大小写、全角冒号、全角竖线、行内空白容错。
3. 未知字段忽略。

**不做**的事（施工文档 §5.3 明文）：不做模糊动作猜测。因此本模块与
``agents/response_parser.py`` **故意不同**：那里为君主的 ``<DECISION>`` 维护了
``_MILITARY_ALIASES`` / ``_DIPLOMATIC_ALIASES`` 别名表，本模块一张都没有。
奏报里写错的动作名不猜、不纠、不映射，原样交给 ``memo_validator`` 去判定与留痕。
详见 ``docs/DECISIONS.md`` D-17。

本模块不认识席位语义，只产出「字段名 → 原始字符串」。按席位分型、取值域、
数值夹回与文本截断全部属于 ``agents/memo_validator.py``。

字段名清单取自提示词专门文档《五席提示词全文》附录 A–D 的 ``[OUTPUT_PROTOCOL]``
模板；本文件只登记**字段名**，不复制任何提示词正文（施工文档 §15 Commit 3 DoD：
「测试中不出现整段提示词」）。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from app.domain.court import CourtSeat

# 奏报输出契约版本。施工文档 §6.1：「``output_contract_version`` 由代码常量管理，
# 解析器按版本兼容；不得在 prompt 字符串中暗藏版本判断。」
# 版本号治理的正是下面这份字段名清单，因此常量与清单同住一个模块。
MEMO_CONTRACT_VERSION: int = 1

# ---------------------------------------------------------------- 字段名契约
# 四席公共头（提示词文档附录 A–D 每份模板都有这六行）。
COMMON_MEMO_FIELDS: tuple[str, ...] = (
    "SEAT",
    "STANCE",
    "ASSESSMENT",
    "URGENCY",
    "RISK_IF_IGNORED",
    "TO_MONARCH",
)

# 各席专属字段，按提示词模板中的书写顺序登记（顺序即 ``memo_validator`` 生成
# 修复提示时复述给模型的行序）。
_WAR_FIELDS: tuple[str, ...] = (
    "PROPOSED_ACTION_1",
    "TARGET_1",
    "PARAMETERS_1",
    "PROPOSED_ACTION_2",
    "TARGET_2",
    "PARAMETERS_2",
    "PROPOSED_ACTION_3",
    "TARGET_3",
    "PARAMETERS_3",
    "BUDGET_REQUEST",
)
_FINANCE_FIELDS: tuple[str, ...] = (
    "BUDGET_CEILING",
    "DEFICIT_FORECAST",
    "CUT_RECOMMENDATION",
    "REVENUE_NOTE",
)
_FOREIGN_FIELDS: tuple[str, ...] = (
    "THREAT_RANKING",
    "PROPOSED_DIPLOMATIC_1",
    "PROPOSED_DIPLOMATIC_2",
    "REPUTATION_COST",
    "BUDGET_REQUEST",
)
_INTERIOR_FIELDS: tuple[str, ...] = (
    "MOBILIZATION_LIMIT",
    "STABILITY_FORECAST",
    "FACTION_MOOD",
    "LONG_TERM_NOTE",
)


def _ordered(seat_fields: tuple[str, ...]) -> tuple[str, ...]:
    """按提示词模板行序拼出该席的完整字段清单。

    模板行序固定为：SEAT / STANCE / ASSESSMENT / <专属字段> / URGENCY /
    RISK_IF_IGNORED / TO_MONARCH。

    Args:
        seat_fields: 该席的专属字段名，按模板书写顺序。

    Returns:
        该席应当出现的全部字段名，按模板行序排列。
    """
    return ("SEAT", "STANCE", "ASSESSMENT") + seat_fields + (
        "URGENCY",
        "RISK_IF_IGNORED",
        "TO_MONARCH",
    )


# 文明层（``world.ruleset_id`` 非空）下内政多出的三行（冻结契约 §5.1）。
# 三行接在 ``LONG_TERM_NOTE`` 之后、``URGENCY`` 之前：公共尾三行的位置四席一致，
# 不得因为开了一个开关就把它们挤到中间。
_INTERIOR_CIV_FIELDS: tuple[str, ...] = _INTERIOR_FIELDS + (
    "BUDGET_REQUEST",
    "PROPOSED_WORKS",
    "RESEARCH_FOCUS",
)

MEMO_FIELDS_BY_SEAT: dict[CourtSeat, tuple[str, ...]] = {
    CourtSeat.WAR_MINISTER: _ordered(_WAR_FIELDS),
    CourtSeat.FINANCE_MINISTER: _ordered(_FINANCE_FIELDS),
    CourtSeat.FOREIGN_MINISTER: _ordered(_FOREIGN_FIELDS),
    CourtSeat.INTERIOR_MINISTER: _ordered(_INTERIOR_FIELDS),
}
"""四席各自的字段名清单（按提示词模板行序）。君主不在此表：君主沿用旧
``<DECISION>`` 块与 ``response_parser``（施工文档 §0.2 / §5.5）。"""

CIV_MEMO_FIELDS_BY_SEAT: dict[CourtSeat, tuple[str, ...]] = {
    **MEMO_FIELDS_BY_SEAT,
    CourtSeat.INTERIOR_MINISTER: _ordered(_INTERIOR_CIV_FIELDS),
}
"""文明层开启时四席的字段名清单。只有内政一席与兼容局不同（10 行 → 13 行）。

【自行决断 D-160】**两张表并存**，而不是给原表直接加三行。理由：契约 §4.3
要求 ``ruleset_id == ""`` 时五席提示词与 B0 一字不差；如果只有一张表，兼容局的
内政模板就会无条件多出三行，那是直接破基线。
"""


def memo_fields_for(seat: CourtSeat, *, civ_enabled: bool = False) -> tuple[str, ...]:
    """取某席在当前开关下应当出现的字段名清单（按模板行序）。

    Args:
        seat: 大臣席位。
        civ_enabled: 文明层是否开启（``world.ruleset_id`` 非空）。

    Returns:
        字段名元组；顺序与提示词模板逐行对应。

    Raises:
        KeyError: ``seat`` 不是四臣之一（君主没有奏报契约）。
    """
    table = CIV_MEMO_FIELDS_BY_SEAT if civ_enabled else MEMO_FIELDS_BY_SEAT
    return table[seat]


# 解析时认得的全部字段名。任何不在此集合中的行都会被忽略（§5.3「未知字段忽略」）。
# 必须是两张表的**并集**：解析器不认识开关，它只认字段名；若漏了文明层三行，
# 模型写对了也会被当成未知字段静默丢掉。
KNOWN_MEMO_FIELDS: frozenset[str] = frozenset(
    name
    for table in (MEMO_FIELDS_BY_SEAT, CIV_MEMO_FIELDS_BY_SEAT)
    for fields in table.values()
    for name in fields
)

_BLOCK_RE = re.compile(r"<\s*MEMO\s*>(.*?)<\s*/\s*MEMO\s*>", re.IGNORECASE | re.DOTALL)
# 与 response_parser._LINE_RE 同形：允许字段名中出现空格与连字符，冒号可为全角。
_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_ \-]*?)\s*[:\uff1a]\s*(.*)$")

_NONE_TOKENS: frozenset[str] = frozenset({"NONE", "NULL", "N/A", "NIL", "--", "-"})
_NONE_CJK: frozenset[str] = frozenset({"\u65e0", "\uff08\u65e0\uff09", "(\u65e0)", "\u6682\u65e0"})


class NoMemoBlock(Exception):
    """响应中没有完整的 ``<MEMO>`` 块。

    施工文档 §5.3 降级规则第 1 条：块缺失属于结构失败，由
    ``minister_repair`` 决定是修一次还是判 ``SICK``。
    """


@dataclass
class ParsedMemo:
    """一份未分型的奏报解析结果。

    Attributes:
        fields: 字段名 → 原始字符串值（已 strip，未做任何取值域判断）。
        fields_present: 实际出现过的字段名集合。缺字段与填 ``NONE`` 是两件事，
            前者是结构问题，后者是内容问题（施工文档 §5.3 降级规则第 1/2 条）。
        block_text: 被采纳的那个 ``<MEMO>`` 块的块内原文。
        raw_text: 模型的完整原始回复，原样保留以便写入 ``AgentCall.raw_response``。
    """

    fields: dict[str, str] = field(default_factory=dict)
    fields_present: set[str] = field(default_factory=set)
    block_text: str = ""
    raw_text: str = ""

    def get(self, key: str) -> str:
        """取某字段的原始字符串。

        Args:
            key: 字段名，须为大写英文原文。

        Returns:
            该字段的原始字符串；字段未出现时返回空串。
        """
        return self.fields.get(key, "")

    def has(self, key: str) -> bool:
        """该字段是否在块中出现过（不论其值是否为 ``NONE``）。

        Args:
            key: 字段名。

        Returns:
            出现过则为 ``True``。
        """
        return key in self.fields_present


def normalize_key(key: str) -> str:
    """把一行的字段名归一为大写下划线原文。

    Args:
        key: 冒号左侧的原始文本。

    Returns:
        归一后的字段名，例如 ``"proposed action 1"`` → ``"PROPOSED_ACTION_1"``。
    """
    return re.sub(r"[\s\-]+", "_", key.strip()).upper()


def normalize_none(value: str | None) -> str | None:
    """把「不使用该字段」的各种写法归一为 ``None``。

    施工文档 §5.3 降级规则第 2 条：可选字段缺失归一为 ``NONE``，不判整席失败。

    Args:
        value: 字段原始字符串，允许为 ``None``。

    Returns:
        去空白后的字符串；若表示「无」则返回 ``None``。
    """
    text = (value or "").strip()
    if not text:
        return None
    if text.upper() in _NONE_TOKENS or text in _NONE_CJK:
        return None
    return text


def normalize_separators(value: str) -> str:
    """把全角分隔符换成半角，供分段字段（竖线三段等）切分使用。

    只处理分隔符本身（竖线、等号、大于号、逗号、括号），**不**对整段文本做
    NFKC 归一——那会把奏报正文里的中文标点一并改写，破坏原文留档。

    Args:
        value: 字段原始字符串。

    Returns:
        分隔符已半角化的字符串。
    """
    table = {
        "\uff5c": "|",  # ｜
        "\u2502": "|",  # │
        "\uff1d": "=",  # ＝
        "\uff1e": ">",  # ＞
        "\u2192": ">",  # →
        "\uff0c": ",",  # ，
        "\u3001": ",",  # 、
        "\uff08": "(",  # （
        "\uff09": ")",  # ）
    }
    return "".join(table.get(ch, ch) for ch in value)


def normalize_digits(value: str) -> str:
    """把全角数字与全角小数点折成半角，便于数值解析。

    Args:
        value: 任意字符串。

    Returns:
        其中的全角数字字符已折为半角的字符串。
    """
    out: list[str] = []
    for ch in value:
        if "\uff10" <= ch <= "\uff19" or ch == "\uff0e":
            out.append(unicodedata.normalize("NFKC", ch))
        else:
            out.append(ch)
    return "".join(out)


def split_segments(value: str) -> list[str]:
    """按竖线切分一个多段字段。

    提示词文档附录 A–D 的硬性格式要求第 8 条规定多段字段用竖线分隔、段数固定。

    Args:
        value: 字段原始字符串。

    Returns:
        去空白后的分段列表；空字符串返回空列表。
    """
    text = normalize_separators(value or "").strip()
    if not text:
        return []
    return [seg.strip() for seg in text.split("|")]


def extract_last_block(text: str) -> str:
    """取最后一个完整 ``<MEMO>`` 块的块内原文。

    Args:
        text: 模型原始回复。

    Returns:
        最后一个完整块的块内文本（已 strip）。

    Raises:
        NoMemoBlock: 文本中没有任何完整的 ``<MEMO> ... </MEMO>`` 配对。
    """
    matches = list(_BLOCK_RE.finditer(text or ""))
    if not matches:
        raise NoMemoBlock("\u54cd\u5e94\u4e2d\u6ca1\u6709\u5b8c\u6574\u7684 <MEMO> \u5757")
    return matches[-1].group(1).strip()


def parse(text: str) -> ParsedMemo:
    """宽松解析最后一个 ``<MEMO>`` 块。

    容错范围：块标签大小写、字段名大小写与空格/连字符写法、半角与全角冒号、
    字段值跨行续写、块外解释文字、未知字段。**不**做动作名猜测（D-17）。

    Args:
        text: 模型原始回复。

    Returns:
        :class:`ParsedMemo`；字段值为未经取值域判断的原始字符串。

    Raises:
        NoMemoBlock: 没有完整的 ``<MEMO>`` 块。
    """
    block = extract_last_block(text)
    buffers: dict[str, list[str]] = {}
    current_key: str | None = None
    for line in block.splitlines():
        match = _LINE_RE.match(line)
        if match:
            key = normalize_key(match.group(1))
            if key in KNOWN_MEMO_FIELDS:
                current_key = key
                buffers.setdefault(key, []).append(match.group(2))
                continue
            # 未知字段：忽略该行，并断开续写，避免把陌生段落粘到上一个合法字段上。
            current_key = None
            continue
        if current_key is not None:
            buffers[current_key].append(line)
    parsed = ParsedMemo(block_text=block, raw_text=text or "")
    for key, chunks in buffers.items():
        parsed.fields[key] = "\n".join(chunks).strip()
        parsed.fields_present.add(key)
    return parsed


def parse_seat(text: str) -> CourtSeat | None:
    """只读出 ``SEAT`` 行，用于在分型前核对席位。

    Args:
        text: 模型原始回复。

    Returns:
        识别出的 :class:`CourtSeat`；``SEAT`` 行缺失或不是四席之一时返回 ``None``。

    Raises:
        NoMemoBlock: 没有完整的 ``<MEMO>`` 块。
    """
    return seat_of(parse(text))


def seat_of(parsed: ParsedMemo) -> CourtSeat | None:
    """从已解析结果中读出席位。

    Args:
        parsed: :func:`parse` 的结果。

    Returns:
        识别出的 :class:`CourtSeat`；无法识别时返回 ``None``。君主席位
        （``MONARCH``）不属于奏报契约，同样返回 ``None``。
    """
    raw = normalize_none(parsed.get("SEAT"))
    if raw is None:
        return None
    token = normalize_key(raw)
    for seat in MEMO_FIELDS_BY_SEAT:
        if token == seat.value:
            return seat
    return None


__all__ = [
    "CIV_MEMO_FIELDS_BY_SEAT",
    "COMMON_MEMO_FIELDS",
    "KNOWN_MEMO_FIELDS",
    "MEMO_CONTRACT_VERSION",
    "MEMO_FIELDS_BY_SEAT",
    "NoMemoBlock",
    "ParsedMemo",
    "extract_last_block",
    "memo_fields_for",
    "normalize_digits",
    "normalize_key",
    "normalize_none",
    "normalize_separators",
    "parse",
    "parse_seat",
    "seat_of",
    "split_segments",
]
