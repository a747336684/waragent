"""术语词典查询（机制 15 · 呈现层；施工文档 B · Commit B0）。

本模块是**纯函数**：只把术语键翻成给模型/前端看的词，不读世界状态、不写世界状态、
不认识引擎。它是 ``lexicon.yaml``（B 侧四文件之一）在代码里的唯一读取口。

为什么必须有兜底而不是直接 ``KeyError``
----------------------------------------
``lexicon.yaml`` 在 B0 时刻**还不存在**（``domain/ruleset.py`` 明写「B 侧文件缺失
是合法的」，``Ruleset.lexicon`` 的默认值是 ``{}``）。而机制 11/14 的提示词从 B1 起
就要开始拼术语。如果查不到就抛异常，等于「词典没写完 → 整局开不了」；如果查不到
返回空串，等于把 ``设施「」已建成`` 这种句子送进模型的上下文——那比露出英文 id
危险得多，因为它读起来像一句完整的话。

所以三条铁律：

1. **永不返回空串。** 兜底链是 ``lexicon → BUILTIN_TERMS → 键本身``。最坏情况下
   模型看到 ``facility.GRANARY.name``，丑但真实，且一眼能看出是词典漏了。
2. **每次兜底都留一条警告。** 兜底是静默降级的反面：调用方必须能数出「这一回合
   有多少个术语没查到」，否则 B2 补 ``lexicon.yaml`` 时没人知道漏了哪些键。
3. **不猜、不翻译、不拼词。** 查不到就是查不到，绝不用 id 去凑一个中文词
   （``WORKSHOP`` → 「工坊」还是「工厂」取决于时代，那是 ``lexicon.yaml`` 的职责，
   不是本模块能替它决定的事）。

键形（冻结契约 §术语键，一个字不改）::

    facility.<id>.name          facility.<id>.desc
    resource.<id>.name
    era.<id>.name
    policy.<id>.name            policy.<id>.option.<option_id>.name
    tech.<id>.name
    legacy.<id>.name

``lexicon.yaml`` 两种写法都认（D-151）：整键平铺（``facility.GRANARY.name: 粮仓``）
与逐段嵌套（``facility: {GRANARY: {name: 粮仓}}``）。先试平铺，再试嵌套；两者都命中
时以平铺为准，并记一条 ``LEXICON_AMBIGUOUS`` 警告——不静默后赢。
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from app.domain.enums import FacilityKind, StrategicResource

# ---------------------------------------------------------------- 键形契约

KEY_FORMS: tuple[str, ...] = (
    "facility.<id>.name",
    "facility.<id>.desc",
    "resource.<id>.name",
    "era.<id>.name",
    "policy.<id>.name",
    "policy.<id>.option.<option_id>.name",
    "tech.<id>.name",
    "legacy.<id>.name",
)
"""冻结契约列出的全部术语键形。新增键形必须先改契约，再改这里。"""

# id 段允许字母、数字、下划线、连字符；**不允许**点号——点号是键的分隔符，
# 放进 id 会让 "policy.a.b.name" 究竟是哪一种键形变成无解。
_ID = r"[A-Za-z0-9_-]+"

_KEY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"^facility\.{_ID}\.(name|desc)$"),
    re.compile(rf"^resource\.{_ID}\.name$"),
    re.compile(rf"^era\.{_ID}\.name$"),
    re.compile(rf"^policy\.{_ID}\.name$"),
    re.compile(rf"^policy\.{_ID}\.option\.{_ID}\.name$"),
    re.compile(rf"^tech\.{_ID}\.name$"),
    re.compile(rf"^legacy\.{_ID}\.name$"),
)


def is_valid_key(key: str) -> bool:
    """该键是否符合契约里的某一条键形。

    Args:
        key: 待检查的术语键。

    Returns:
        符合任一冻结键形则 ``True``。
    """
    return any(pattern.match(key) for pattern in _KEY_PATTERNS)


# ---------------------------------------------------------------- 键构造器
# 全部走函数而不是让调用方拼字符串：拼错的键要到运行时才暴露成一条警告，
# 而走函数拼错的是**参数名**，静态就能看出来。


def facility_key(facility: FacilityKind | str, field_name: str = "name") -> str:
    """设施术语键。``field_name`` 只能是 ``name`` 或 ``desc``。"""
    if field_name not in ("name", "desc"):
        raise ValueError(f"facility key field must be 'name' or 'desc', got {field_name!r}")
    return f"facility.{_raw(facility)}.{field_name}"


def resource_key(resource: StrategicResource | str) -> str:
    """战略资源术语键。"""
    return f"resource.{_raw(resource)}.name"


def era_key(era_id: str) -> str:
    """时代术语键。时代 id 来自 ``tech.yaml`` 的 ``eras[].id``，不是枚举。"""
    return f"era.{era_id}.name"


def policy_key(axis_id: str) -> str:
    """国策轴术语键。轴 id 来自 ``policy.yaml`` 的 ``axes[].id``。"""
    return f"policy.{axis_id}.name"


def policy_option_key(axis_id: str, option_id: str) -> str:
    """国策轴某一档的术语键。"""
    return f"policy.{axis_id}.option.{option_id}.name"


def tech_key(tech_id: str) -> str:
    """技术术语键。"""
    return f"tech.{tech_id}.name"


def legacy_key(legacy_id: str) -> str:
    """史册功业术语键。**不是**本朝之志——后者一局一个，不进术语词典。"""
    return f"legacy.{legacy_id}.name"


def _raw(value: Any) -> str:
    return str(getattr(value, "value", value))


# ---------------------------------------------------------------- 内置兜底表
# 只登记**代码里已经有中立 id 的枚举**（A1 冻结的 FacilityKind / StrategicResource）。
# 时代 / 国策 / 技术 / 功业一律**不进**此表：它们的 id 由规则包定义，代码里根本
# 没有可兜的词，硬编一个就是替 lexicon.yaml 拍板。
#
# 这里的词是「中性直译」，不带时代色彩：WORKSHOP 写「作坊」而不是「工坊/工厂」，
# 因为哪一个对取决于时代，那正是 lexicon.yaml 存在的理由。
BUILTIN_TERMS: dict[str, str] = {
    facility_key(FacilityKind.GRANARY): "粮仓",
    facility_key(FacilityKind.WORKSHOP): "作坊",
    facility_key(FacilityKind.FORTRESS): "要塞",
    facility_key(FacilityKind.ROAD): "道路",
    facility_key(FacilityKind.MARKET): "市集",
    resource_key(StrategicResource.IRON): "铁",
    resource_key(StrategicResource.HORSE): "马",
    resource_key(StrategicResource.SALT): "盐",
    resource_key(StrategicResource.TIMBER): "木材",
    resource_key(StrategicResource.COAL): "煤",
    resource_key(StrategicResource.OIL): "石油",
    resource_key(StrategicResource.URANIUM): "铀",
}


# ---------------------------------------------------------------- 查询结果

ResolvedFrom = Literal["LEXICON", "BUILTIN", "KEY"]
"""术语最终从哪儿来。``LEXICON`` 才是正常路径，其余两种都伴随警告。"""

EMPTY_KEY_TERM: str = "<lexicon:empty-key>"
"""空键的兜底词。

空字符串当键是调用方的 bug，但铁律一（永不返回空串）比这个 bug 更要紧：
拿键本身兜底在此处正好兜出一个空串。故此处换成一个不可能被误读成人话的
机器标记：它会跟着 ``LEXICON_MALFORMED_KEY`` 一起被数出来。
"""

WARN_MALFORMED_KEY = "LEXICON_MALFORMED_KEY"
WARN_MISS_BUILTIN = "LEXICON_MISS_BUILTIN"
WARN_MISS_KEY = "LEXICON_MISS_KEY"
WARN_EMPTY_VALUE = "LEXICON_EMPTY_VALUE"
WARN_AMBIGUOUS = "LEXICON_AMBIGUOUS"


@dataclass(frozen=True)
class LexiconLookup:
    """一次术语查询的完整结果。

    Attributes:
        key: 被查的术语键（原样保留，便于把警告贴回具体的键）。
        term: 最终用词。**恒非空**。
        resolved_from: 用词的来源。
        warnings: 本次查询产生的警告码（``[]`` 表示 ``lexicon.yaml`` 正常命中）。
    """

    key: str
    term: str
    resolved_from: ResolvedFrom
    warnings: tuple[str, ...] = ()

    @property
    def is_fallback(self) -> bool:
        """是否走了兜底（即 ``lexicon.yaml`` 没给出可用的词）。"""
        return self.resolved_from != "LEXICON"


@dataclass
class LexiconWarnings:
    """一批查询的警告累加器。

    存在的理由是「兜底必须可数」：提示词渲染一回合会查几十个键，逐个打日志没人看，
    但 ``total`` 从 0 变成 37 是一眼能发现的。

    Attributes:
        counts: 警告码 → 次数。
        keys_by_code: 警告码 → 触发它的键（去重、保序），用于「到底漏了哪些键」。
    """

    counts: dict[str, int] = field(default_factory=dict)
    keys_by_code: dict[str, list[str]] = field(default_factory=dict)

    @property
    def total(self) -> int:
        """警告总数。``0`` = 本批全部命中 ``lexicon.yaml``。"""
        return sum(self.counts.values())

    def record(self, lookup: LexiconLookup) -> None:
        """把一次查询的警告并入本累加器。"""
        for code in lookup.warnings:
            self.counts[code] = self.counts.get(code, 0) + 1
            bucket = self.keys_by_code.setdefault(code, [])
            if lookup.key not in bucket:
                bucket.append(lookup.key)

    def as_lines(self) -> list[str]:
        """渲染成人读行，按警告码字典序，便于写进纪要或测试断言。"""
        lines: list[str] = []
        for code in sorted(self.counts):
            keys = "、".join(self.keys_by_code.get(code, ()))
            lines.append(f"{code} x{self.counts[code]}: {keys}")
        return lines


# ---------------------------------------------------------------- 查询实现


def _flat_hit(lexicon: Mapping[str, Any], key: str) -> Any:
    """整键平铺写法：``{"facility.GRANARY.name": "粮仓"}``。"""
    return lexicon.get(key)


def _nested_hit(lexicon: Mapping[str, Any], key: str) -> Any:
    """逐段嵌套写法：``{"facility": {"GRANARY": {"name": "粮仓"}}}``。

    中途遇到非 mapping 就当没命中——不抛异常：一份写歪的 ``lexicon.yaml``
    应该退化成「术语缺失 + 警告」，而不是让整局开不了。
    """
    node: Any = lexicon
    for part in key.split("."):
        if not isinstance(node, Mapping):
            return None
        node = node.get(part)
        if node is None:
            return None
    return node


def _usable(value: Any) -> str | None:
    """把词典里的值收成可用词；空串 / 纯空白 / 非标量一律视为不可用。"""
    if value is None or isinstance(value, Mapping) or isinstance(value, (list, tuple, set)):
        return None
    text = str(value).strip()
    return text or None


def lookup_term(key: str, *, lexicon: Mapping[str, Any] | None = None) -> LexiconLookup:
    """查一个术语键，返回完整结果（含来源与警告）。

    这是本模块唯一的查询实现；``term_for`` 只是它的取词捷径。

    Args:
        key: 术语键，形如 ``facility.GRANARY.name``。
        lexicon: ``Ruleset.lexicon`` 那一段；``None`` 或 ``{}`` 表示 B 侧词典未到。

    Returns:
        LexiconLookup: ``term`` 恒非空。
    """
    warnings: list[str] = []
    if not is_valid_key(key):
        # 键形不合法**也要**给词：拿键本身当词，同时把它标成畸形键。
        # 抛异常会让一个拼错的键炸掉整段提示词，代价远大于露出一个丑字符串。
        warnings.append(WARN_MALFORMED_KEY)

    table = lexicon or {}
    flat = _usable(_flat_hit(table, key))
    nested = _usable(_nested_hit(table, key))
    if flat is not None and nested is not None and flat != nested:
        warnings.append(WARN_AMBIGUOUS)
    hit = flat if flat is not None else nested
    if hit is not None:
        return LexiconLookup(key=key, term=hit, resolved_from="LEXICON", warnings=tuple(warnings))

    # 词典里有这个键但值是空的，与「压根没这个键」是两件事：前者是写错了，
    # 后者是还没写。分开记，B2 补词典时才知道该改哪一行。
    if key in table or _nested_hit(table, key) is not None:
        warnings.append(WARN_EMPTY_VALUE)

    builtin = BUILTIN_TERMS.get(key)
    if builtin:
        warnings.append(WARN_MISS_BUILTIN)
        return LexiconLookup(
            key=key, term=builtin, resolved_from="BUILTIN", warnings=tuple(warnings)
        )

    warnings.append(WARN_MISS_KEY)
    # 铁律一的最后一道门：键本身也可能是空的（``term_for("")``）。
    fallback = key.strip() or EMPTY_KEY_TERM
    return LexiconLookup(
        key=key, term=fallback, resolved_from="KEY", warnings=tuple(warnings)
    )


def term_for(
    key: str,
    *,
    lexicon: Mapping[str, Any] | None = None,
    warnings: LexiconWarnings | None = None,
) -> str:
    """查一个术语键，只取用词；顺手把警告记进累加器。

    Args:
        key: 术语键。
        lexicon: ``Ruleset.lexicon`` 那一段。
        warnings: 可选累加器。传了就把本次警告并进去。

    Returns:
        str: **恒非空**的用词。
    """
    lookup = lookup_term(key, lexicon=lexicon)
    if warnings is not None:
        warnings.record(lookup)
    return lookup.term


def resolve_terms(
    keys: Iterable[str], *, lexicon: Mapping[str, Any] | None = None
) -> tuple[dict[str, str], LexiconWarnings]:
    """批量查询。

    Args:
        keys: 术语键序列（可含重复，结果按键去重）。
        lexicon: ``Ruleset.lexicon`` 那一段。

    Returns:
        ``(键 → 用词, 警告累加器)``。累加器的 ``total`` 为 0 时表示全部命中词典。
    """
    terms: dict[str, str] = {}
    warnings = LexiconWarnings()
    for key in keys:
        if key in terms:
            continue
        lookup = lookup_term(key, lexicon=lexicon)
        warnings.record(lookup)
        terms[key] = lookup.term
    return terms, warnings


__all__ = [
    "BUILTIN_TERMS",
    "EMPTY_KEY_TERM",
    "KEY_FORMS",
    "WARN_AMBIGUOUS",
    "WARN_EMPTY_VALUE",
    "WARN_MALFORMED_KEY",
    "WARN_MISS_BUILTIN",
    "WARN_MISS_KEY",
    "LexiconLookup",
    "LexiconWarnings",
    "ResolvedFrom",
    "era_key",
    "facility_key",
    "is_valid_key",
    "legacy_key",
    "lookup_term",
    "policy_key",
    "policy_option_key",
    "resolve_terms",
    "resource_key",
    "tech_key",
    "term_for",
]
