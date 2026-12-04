"""国策与遗产：状态容器 + 规则解析。**B 方独占文件**。

A1 只建空容器，之后 A 一行不再动（冻结契约 §2.3 / §12）。
类名与字段名由 §4.2 冻结：B 只往里加，不改名、不改现有字段含义。

**国策轴 ID 是字串，不是枚举**（§4.1）：取 ``policy.yaml`` 的 ``axes[].id``。
国策与遗产同住一个文件，是因为两者共用同一个「君主任期」时间尺度，
分两个文件会逗出一堆跳文件的互相引用。

B3（机制 14）在此填入四轴、冷却、改弦解析与两个源的修正项。

三条本模块自己的纪律：

1. **不导入 ``app.domain.court``**。``world.py`` 引用本模块的容器类，若本模块
   再去导 ``court.py``，就多一条绕回 ``world`` 的潜在环。四个大臣席位在这里
   用字面字串校验（值与 ``CourtSeat`` 逐字一致，见 ``MINISTER_SEATS``）。
2. **冷却是时长，一律走 ``turns_for()``**（§7.3 的明文警告：用 ``per_turn()``
   会把三十年的冷却算成六回合）。规则包里只写年，不写回合。
3. **解析函数永不抛异常**（§7.4）：改弦是「可以不发生」的事，解析失败等于
   本回合不改弦，不重试、不修补。加载期校验才抛 ``RulesetError``。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from app.domain.court_ruleset import civ_enabled, court_ruleset
from app.domain.modifiers import (
    UNWIRED_KINDS,
    ModifierKind,
    ModifierScope,
)
from app.domain.ruleset import RulesetError, turns_for

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.world import WorldState


class _PBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LegacyMark(_PBase):
    """一份君主遗产。``kind`` 与 ``era`` 均取规则包里的字串 ID。"""

    kind: str = ""
    turn: int = Field(default=0, ge=0)  # 认定发生的回合
    note: str = ""


class ReignGoal(_PBase):
    """当代君主自报的治世目标。``None`` 表示尚未立目标，与「目标为空串」不同。

    **本朝之志不是史册功业**（冻结契约 §0.4.3）：``ReignGoal`` 一局一个，
    决定四轴的**初始**位置与终局评判，**不产生任何逐回合修正项**——
    逐回合的痕迹是 ``LegacyMark`` 的事。若让本朝之志也占 ``LEGACY`` 源，
    「立志」就变成了「开局免费加成」，那是两个机制被焊成一个。
    """

    goal_id: str = ""
    stated_turn: int = Field(default=0, ge=0)
    fulfilled: bool | None = None


class CountryPolicyState(_PBase):
    """一国的国策与遗产状态。类名由契约 §4.2 冻结。

    ``axes``：轴 ID → 当前位置。用 dict 而不用固定字段，因为轴的集合由规则包定。
    ``reign_goal`` 可为 ``None``：「未立目标」和「立了一个空目标」必须能区分，
    否则 B 无法判断该不该向君主追问。

    B3 增补两位（[自行决断 D-177]，均带默认值，旧快照缺键不会反序列化失败）：

    * ``active``：轴 ID → **当前选项 ID**。A1 已有的 ``axes`` 值类型是
      ``float``（轴上的连续位置），存不下 ``policy.yaml`` 里 ``options[].id``
      这样的字串；施工文档 B §4.2 的字段清单要的是选项 ID。两者语义不同，
      故并存不改名：``axes`` 留给将来的连续轴，``active`` 是本步真正用的那位。
    * ``changed_turn``：轴 ID → 上次改弦的回合号。§7.3 的冷却是**逐轴**的
      （``turn - changed_turn[axis]``），A1 已有的 ``last_shift_turn`` 只有
      一个标量，无法表达四条各自独立的冷却；它保留为「最近一次任何轴改弦」
      的便捷位，由 ``apply_policy_shift`` 一并维护。
    """

    axes: dict[str, float] = Field(default_factory=dict)
    legacies: list[LegacyMark] = Field(default_factory=list)
    reign_goal: ReignGoal | None = None
    last_shift_turn: int = Field(default=0, ge=0)  # 上一次国策移动的回合
    # B3 第二次字段增补，同 [自行决断 D-177] 口径：§7.1「连续 N 回合未战」是
    # 跨回合的累计量，钩子里的按回合缓冲只留最新一回合，存不住它；只有随快照
    # 走的状态才存得住。开战即把起点推到当年，于是「未战」永远是连续的。
    peace_since_turn: int = Field(default=0, ge=0)
    # —— B3 增补（D-177）——
    active: dict[str, str] = Field(default_factory=dict)
    changed_turn: dict[str, int] = Field(default_factory=dict)


# ================================================================ 规则包侧

#: 四个大臣席位，值与 ``domain.court.CourtSeat`` 逐字一致（见模块 docstring 纪律 1）。
MINISTER_SEATS: tuple[str, ...] = (
    "WAR_MINISTER",
    "FINANCE_MINISTER",
    "FOREIGN_MINISTER",
    "INTERIOR_MINISTER",
)

#: 四轴与四席一一对应，故轴数恒为 4（§7.5 的加载期校验之一）。
POLICY_AXIS_COUNT = len(MINISTER_SEATS)

#: 改弦极小调用的输出格式（§7.4）。整个回应只允许这一行。
POLICY_SHIFT_PATTERN = re.compile(
    r"<POLICY_SHIFT>\s*([^|<>]+?)\s*\|\s*([^|<>]+?)\s*\|\s*([^<>]*?)\s*</POLICY_SHIFT>"
)

#: 改弦理由入纪要，过长会挤掉纪要第 3 段的其他子项。
SHIFT_REASON_MAX_CHARS = 60

# —— 告警码。一条退化一条告警：不报错、不静默（§6.2 的老规矩）。——
WARN_RULESET_UNPRICED = "POLICY_RULESET_UNPRICED"
WARN_COOLDOWN_UNSET = "POLICY_COOLDOWN_UNSET"
WARN_MODIFIER_MALFORMED = "POLICY_MODIFIER_MALFORMED"
WARN_MODIFIER_KIND_UNKNOWN = "POLICY_MODIFIER_KIND_UNKNOWN"
WARN_MODIFIER_SCOPE_UNSUPPORTED = "POLICY_MODIFIER_SCOPE_UNSUPPORTED"
WARN_LEGACY_CONDITION_UNKNOWN = "LEGACY_CONDITION_UNKNOWN"
WARN_ACTIVE_OPTION_UNKNOWN = "POLICY_ACTIVE_OPTION_UNKNOWN"

#: 修正项的 scope 本步只支持这两档（与 B2 的科技侧一致）。
_SUPPORTED_SCOPES = (ModifierScope.COUNTRY, ModifierScope.WORLD)


@dataclass(frozen=True)
class PolicyModifierSpec:
    """规则包里的一条修正声明（还没绑到具体国家）。

    ``add is None`` / ``mul is None`` = 规则包还没填价（B5 前的常态）。
    留 ``None`` 而不是落 0.0/1.0，是为了让「未定价」和「明确写了零效果」
    在校验里可分辨——前者该告警，后者是作者的选择。
    """

    kind: ModifierKind
    add: float | None = None
    mul: float | None = None
    scope: ModifierScope = ModifierScope.COUNTRY

    @property
    def priced(self) -> bool:
        """是否至少填了一侧价。"""
        return self.add is not None or self.mul is not None

    @property
    def direction(self) -> int:
        """这条修正是「得」（+1）、「失」（-1）还是中性/未定价（0）。

        判据只看数值符号：``add > 0`` 或 ``mul > 1`` 为得，反向为失。
        这是 §7.5「有得有失」在代码里唯一可机械判定的口径——十四个 kind
        的语义方向各不相同，若要按 kind 逐个写「多了算好还是算坏」，
        那张表本身就会成为下一个要维护的契约。
        """
        score = 0
        if self.add is not None:
            score += 1 if self.add > 0 else (-1 if self.add < 0 else 0)
        if self.mul is not None:
            score += 1 if self.mul > 1.0 else (-1 if self.mul < 1.0 else 0)
        return 1 if score > 0 else (-1 if score < 0 else 0)


@dataclass(frozen=True)
class PolicyOption:
    """一条轴上的一个选项。"""

    id: str
    modifiers: tuple[PolicyModifierSpec, ...] = ()


@dataclass(frozen=True)
class PolicyAxis:
    """一条国策轴。``seat`` 是这条轴的归属席位（四轴四席一一对应）。"""

    id: str
    seat: str
    default_option: str
    cooldown_years: float | None = None
    options: tuple[PolicyOption, ...] = ()

    def option(self, option_id: str) -> PolicyOption | None:
        """按 ID 取选项；没有就是 ``None``。"""
        for opt in self.options:
            if opt.id == option_id:
                return opt
        return None

    @property
    def option_ids(self) -> tuple[str, ...]:
        """本轴全部选项 ID，按声明顺序。"""
        return tuple(opt.id for opt in self.options)


@dataclass(frozen=True)
class LegacySpec:
    """一枚遗产。``condition_type`` 由规则包声明（§7.1），本步只认已接线的几种。"""

    id: str
    condition_type: str = ""
    condition_years: float | None = None
    modifiers: tuple[PolicyModifierSpec, ...] = ()


@dataclass(frozen=True)
class ReignGoalSpec:
    """规则包声明的一条本朝之志及其四轴初始位置（D-196）。"""

    id: str
    title: str = ""
    initial_options: tuple[tuple[str, str], ...] = ()
    condition_type: str = ""
    target_id: str = ""
    target_value: float | None = None

    def initial_option(self, axis_id: str) -> str:
        for configured_axis, option_id in self.initial_options:
            if configured_axis == axis_id:
                return option_id
        return ""


@dataclass(frozen=True)
class PolicyRules:
    """一份规则包里的国策与遗产规格。"""

    axes: tuple[PolicyAxis, ...] = ()
    legacies: tuple[LegacySpec, ...] = ()
    reign_goals: tuple[ReignGoalSpec, ...] = ()
    default_reign_goal: str = ""
    warnings: tuple[str, ...] = ()

    def axis(self, axis_id: str) -> PolicyAxis | None:
        """按 ID 取轴。"""
        for ax in self.axes:
            if ax.id == axis_id:
                return ax
        return None

    def axis_for_seat(self, seat: str) -> PolicyAxis | None:
        """取某席位那条轴。提示词里「四席按位只看自己那条轴」靠它。"""
        wanted = str(getattr(seat, "value", seat) or "")
        for ax in self.axes:
            if ax.seat == wanted:
                return ax
        return None

    def legacy(self, legacy_id: str) -> LegacySpec | None:
        """按 ID 取遗产规格。"""
        for mark in self.legacies:
            if mark.id == legacy_id:
                return mark
        return None

    def reign_goal(self, goal_id: str) -> ReignGoalSpec | None:
        """按 ID 取本朝之志；目标与史册功业是两套不同规格。"""
        for goal in self.reign_goals:
            if goal.id == goal_id:
                return goal
        return None

    @property
    def axis_ids(self) -> tuple[str, ...]:
        """四条轴的 ID，按声明顺序。"""
        return tuple(ax.id for ax in self.axes)

    @property
    def priced(self) -> bool:
        """本包是否至少给一条国策修正填了价。"""
        for ax in self.axes:
            for opt in ax.options:
                if any(spec.priced for spec in opt.modifiers):
                    return True
        return False


# ---------------------------------------------------------------- 解析
def _as_float(raw: object) -> float | None:
    """YAML 的 ``~`` / 空串 / 不可解析值一律当「未填价」。"""
    if raw is None or raw == "":
        return None
    try:
        return float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _parse_modifiers(
    raw: object, *, where: str, warnings: list[str], errors: list[str]
) -> tuple[PolicyModifierSpec, ...]:
    """解析一组修正声明。

    未接线的两个 kind 出现即**加载报错**（契约 §2.4 / §十五 清单那一条）；
    kind 拼错、scope 不支持、条目不是 mapping 都只降级 + 告警，
    因为那些是规则包作者的笔误，不该让整局开不起来。
    """
    if not raw:
        return ()
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        warnings.append(WARN_MODIFIER_MALFORMED)
        return ()

    specs: list[PolicyModifierSpec] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            warnings.append(WARN_MODIFIER_MALFORMED)
            continue
        kind_name = str(entry.get("kind", "") or "")
        if kind_name in {k.value for k in UNWIRED_KINDS}:
            errors.append(
                f"{where} declares modifier kind {kind_name!r}, "
                "which is not wired in this step (契约 §2.4)"
            )
            continue
        try:
            kind = ModifierKind(kind_name)
        except ValueError:
            warnings.append(WARN_MODIFIER_KIND_UNKNOWN)
            continue
        scope_name = str(entry.get("scope", ModifierScope.COUNTRY.value) or "")
        try:
            scope = ModifierScope(scope_name)
        except ValueError:
            warnings.append(WARN_MODIFIER_SCOPE_UNSUPPORTED)
            continue
        if scope not in _SUPPORTED_SCOPES:
            warnings.append(WARN_MODIFIER_SCOPE_UNSUPPORTED)
            continue
        specs.append(
            PolicyModifierSpec(
                kind=kind,
                add=_as_float(entry.get("add")),
                mul=_as_float(entry.get("mul")),
                scope=scope,
            )
        )
    return tuple(specs)


def _check_gain_and_loss(axis_id: str, option: PolicyOption, errors: list[str]) -> None:
    """§7.5：**每条轴的每个选项必须同时有得有失**，加载期校验。

    理由（文档原话）：单向受益的选项不是选择，是免费午餐，不会产生任何朝议张力。

    分两种情形，因为 B5 之前所有数值都是 ``~``：

    * **已定价**：必须至少一条「得」且至少一条「失」，否则报错。
    * **未定价**：数值全空时符号无从判断，退一步只校验**形状**——
      至少声明两条修正。这样作者在填价之前就已经被迫写下「代价那一条」，
      填价时不至于发现结构里没地方放它。
    """
    specs = option.modifiers
    if any(spec.priced for spec in specs):
        directions = {spec.direction for spec in specs}
        if 1 not in directions or -1 not in directions:
            errors.append(
                f"policy axis {axis_id!r} option {option.id!r} must have both a gain "
                "and a loss (§7.5): priced modifiers are all in one direction"
            )
        return
    if len(specs) < 2:
        errors.append(
            f"policy axis {axis_id!r} option {option.id!r} must declare at least two "
            "modifiers so that a gain and a loss both have a slot (§7.5)"
        )


def parse_policy_rules(raw: object) -> PolicyRules:
    """解析 ``policy.yaml`` 的 ``policy`` 段。

    Args:
        raw: 规则包里 ``policy`` 段的原始 mapping；``None`` / 空 = 本包无国策。

    Returns:
        解析好的 :class:`PolicyRules`；本包没写国策时返回空规格（不是 ``None``）。

    Raises:
        RulesetError: 轴数不为四、席位重复或不认识、缺默认选项、
            某选项没有得失、或出现未接线的 kind。**加载期就要炸**——
            这些都不是运行时能降级的东西：四轴与四席错位会让某个大臣
            永远看不到自己那条轴，而那种缺失在日志里是静默的。
    """
    if not raw:
        return PolicyRules()
    if not isinstance(raw, Mapping):
        raise RulesetError(["policy.yaml: top level must be a mapping"])

    errors: list[str] = []
    warnings: list[str] = []

    axes: list[PolicyAxis] = []
    raw_axes = raw.get("axes") or []
    if not isinstance(raw_axes, Sequence) or isinstance(raw_axes, (str, bytes)):
        raise RulesetError(["policy.yaml: 'axes' must be a list"])

    seen_axis_ids: set[str] = set()
    seat_owner: dict[str, str] = {}
    for entry in raw_axes:
        if not isinstance(entry, Mapping):
            errors.append("policy.yaml: every axis must be a mapping")
            continue
        axis_id = str(entry.get("id", "") or "")
        if not axis_id:
            errors.append("policy.yaml: every axis needs a non-empty 'id'")
            continue
        if axis_id in seen_axis_ids:
            errors.append(f"policy.yaml: duplicate axis id {axis_id!r}")
            continue
        seen_axis_ids.add(axis_id)

        seat = str(entry.get("seat", "") or "")
        if seat not in MINISTER_SEATS:
            errors.append(
                f"policy axis {axis_id!r} declares seat {seat!r}; "
                f"must be one of {', '.join(MINISTER_SEATS)}"
            )
        elif seat in seat_owner:
            errors.append(
                f"policy axes {seat_owner[seat]!r} and {axis_id!r} both claim seat "
                f"{seat!r}; the four axes map one-to-one onto the four ministers (§7.5)"
            )
        else:
            seat_owner[seat] = axis_id

        raw_options = entry.get("options") or []
        options: list[PolicyOption] = []
        if not isinstance(raw_options, Sequence) or isinstance(raw_options, (str, bytes)):
            errors.append(f"policy axis {axis_id!r}: 'options' must be a list")
            raw_options = []
        seen_option_ids: set[str] = set()
        for raw_option in raw_options:
            if not isinstance(raw_option, Mapping):
                errors.append(f"policy axis {axis_id!r}: every option must be a mapping")
                continue
            option_id = str(raw_option.get("id", "") or "")
            if not option_id:
                errors.append(f"policy axis {axis_id!r}: every option needs an 'id'")
                continue
            if option_id in seen_option_ids:
                errors.append(
                    f"policy axis {axis_id!r}: duplicate option id {option_id!r}"
                )
                continue
            seen_option_ids.add(option_id)
            option = PolicyOption(
                id=option_id,
                modifiers=_parse_modifiers(
                    raw_option.get("modifiers"),
                    where=f"policy axis {axis_id!r} option {option_id!r}",
                    warnings=warnings,
                    errors=errors,
                ),
            )
            _check_gain_and_loss(axis_id, option, errors)
            options.append(option)

        if len(options) < 2:
            errors.append(
                f"policy axis {axis_id!r} needs at least two options; "
                "an axis with one option is not a choice"
            )

        default_option = str(entry.get("default", "") or "")
        option_ids = {opt.id for opt in options}
        if not default_option:
            errors.append(f"policy axis {axis_id!r} must declare a 'default' option")
        elif default_option not in option_ids:
            errors.append(
                f"policy axis {axis_id!r} default {default_option!r} is not one of its "
                "options"
            )

        cooldown = _as_float(entry.get("cooldown_years"))
        if cooldown is None:
            warnings.append(WARN_COOLDOWN_UNSET)
        axes.append(
            PolicyAxis(
                id=axis_id,
                seat=seat,
                default_option=default_option,
                cooldown_years=cooldown,
                options=tuple(options),
            )
        )

    if axes and len(axes) != POLICY_AXIS_COUNT:
        errors.append(
            f"policy.yaml must declare exactly {POLICY_AXIS_COUNT} axes "
            f"(one per minister seat), got {len(axes)}"
        )
    if axes and len(seat_owner) != POLICY_AXIS_COUNT:
        missing = [s for s in MINISTER_SEATS if s not in seat_owner]
        if missing:
            errors.append(
                "policy.yaml leaves these minister seats without an axis: "
                + ", ".join(missing)
            )

    # D-196：目标由规则包声明，并完整决定四轴初值。这里在加载期把轴名和
    # 选项名全部交叉校验，避免开局时静默退回默认值而让两种目标实际相同。
    reign_goals: list[ReignGoalSpec] = []
    raw_goals = raw.get("reign_goals") or []
    if raw_goals and (
        not isinstance(raw_goals, Sequence) or isinstance(raw_goals, (str, bytes))
    ):
        errors.append("policy.yaml: 'reign_goals' must be a list")
        raw_goals = []
    seen_goal_ids: set[str] = set()
    axes_by_id = {axis.id: axis for axis in axes}
    for entry in raw_goals:
        if not isinstance(entry, Mapping):
            errors.append("policy.yaml: every reign goal must be a mapping")
            continue
        goal_id = str(entry.get("id", "") or "")
        if not goal_id:
            errors.append("policy.yaml: every reign goal needs a non-empty 'id'")
            continue
        if goal_id in seen_goal_ids:
            errors.append(f"policy.yaml: duplicate reign goal id {goal_id!r}")
            continue
        seen_goal_ids.add(goal_id)
        raw_initial = entry.get("initial_options") or {}
        if not isinstance(raw_initial, Mapping):
            errors.append(
                f"reign goal {goal_id!r}: 'initial_options' must be a mapping"
            )
            raw_initial = {}
        configured = {str(axis_id): str(option_id) for axis_id, option_id in raw_initial.items()}
        missing_axes = sorted(set(axes_by_id) - set(configured))
        extra_axes = sorted(set(configured) - set(axes_by_id))
        if missing_axes:
            errors.append(
                f"reign goal {goal_id!r} does not set all four axes; missing "
                + ", ".join(missing_axes)
            )
        if extra_axes:
            errors.append(
                f"reign goal {goal_id!r} names unknown axes: " + ", ".join(extra_axes)
            )
        for axis_id, option_id in configured.items():
            axis = axes_by_id.get(axis_id)
            if axis is not None and option_id not in axis.option_ids:
                errors.append(
                    f"reign goal {goal_id!r} selects unknown option {option_id!r} "
                    f"for axis {axis_id!r}"
                )
        condition = entry.get("condition") or {}
        if not isinstance(condition, Mapping):
            condition = {}
        reign_goals.append(
            ReignGoalSpec(
                id=goal_id,
                title=str(entry.get("title", "") or goal_id),
                initial_options=tuple(
                    (axis.id, configured.get(axis.id, "")) for axis in axes
                ),
                condition_type=str(condition.get("type", "") or ""),
                target_id=str(condition.get("target_id", "") or ""),
                target_value=_as_float(condition.get("value", condition.get("years"))),
            )
        )
    default_reign_goal = str(raw.get("default_reign_goal", "") or "")
    if reign_goals and not default_reign_goal:
        errors.append("policy.yaml: reign_goals require 'default_reign_goal'")
    elif default_reign_goal and default_reign_goal not in seen_goal_ids:
        errors.append(
            f"policy.yaml: default_reign_goal {default_reign_goal!r} is not declared"
        )

    legacies: list[LegacySpec] = []
    raw_legacies = raw.get("legacies") or []
    if raw_legacies and (
        not isinstance(raw_legacies, Sequence) or isinstance(raw_legacies, (str, bytes))
    ):
        errors.append("policy.yaml: 'legacies' must be a list")
        raw_legacies = []
    seen_legacy_ids: set[str] = set()
    for entry in raw_legacies:
        if not isinstance(entry, Mapping):
            errors.append("policy.yaml: every legacy must be a mapping")
            continue
        legacy_id = str(entry.get("id", "") or "")
        if not legacy_id:
            errors.append("policy.yaml: every legacy needs a non-empty 'id'")
            continue
        if legacy_id in seen_legacy_ids:
            errors.append(f"policy.yaml: duplicate legacy id {legacy_id!r}")
            continue
        seen_legacy_ids.add(legacy_id)
        condition = entry.get("condition") or {}
        if not isinstance(condition, Mapping):
            warnings.append(WARN_LEGACY_CONDITION_UNKNOWN)
            condition = {}
        legacies.append(
            LegacySpec(
                id=legacy_id,
                condition_type=str(condition.get("type", "") or ""),
                condition_years=_as_float(condition.get("years")),
                modifiers=_parse_modifiers(
                    entry.get("modifiers"),
                    where=f"legacy {legacy_id!r}",
                    warnings=warnings,
                    errors=errors,
                ),
            )
        )

    if errors:
        raise RulesetError(errors)

    rules = PolicyRules(
        axes=tuple(axes),
        legacies=tuple(legacies),
        reign_goals=tuple(reign_goals),
        default_reign_goal=default_reign_goal,
        warnings=tuple(dict.fromkeys(warnings)),
    )
    if rules.axes and not rules.priced:
        rules = PolicyRules(
            axes=rules.axes,
            legacies=rules.legacies,
            reign_goals=rules.reign_goals,
            default_reign_goal=rules.default_reign_goal,
            warnings=tuple(dict.fromkeys((*rules.warnings, WARN_RULESET_UNPRICED))),
        )
    return rules


_POLICY_RULES_CACHE: dict[str, PolicyRules] = {}


def clear_policy_rules_cache() -> None:
    """清空解析缓存。切规则包或测试之间必须调；否则会读到上一包的四轴。"""
    _POLICY_RULES_CACHE.clear()


def policy_rules(world: "WorldState") -> PolicyRules | None:
    """取本局的国策规格；兼容模式或规则包读不到时返回 ``None``。

    读规则包一律走 ``domain/court_ruleset.court_ruleset()``（D-162 的唯一入口：
    带缓存、读失败落默认且不抛）。解析结果按 ``ruleset_id`` 再缓存一层，
    因为每回合五席渲染都会问它一次。
    """
    if not civ_enabled(world):
        return None
    ruleset = court_ruleset(world)
    if ruleset is None:
        return None
    key = str(getattr(world, "ruleset_id", "") or "")
    cached = _POLICY_RULES_CACHE.get(key)
    if cached is None:
        cached = parse_policy_rules(getattr(ruleset, "policy", None))
        _POLICY_RULES_CACHE[key] = cached
    return cached


# ---------------------------------------------------------------- 状态访问
def policy_state(world: "WorldState", country_id: str) -> CountryPolicyState | None:
    """只读取，不创建。没有就是没有——渲染层用这个。"""
    return (getattr(world, "country_policy", None) or {}).get(country_id)


def ensure_policy_state(
    world: "WorldState",
    country_id: str,
    *,
    turn: int = 0,
    rules: PolicyRules | None = None,
) -> CountryPolicyState:
    """取一国国策状态，缺则按规则包的默认选项建账。

    ``changed_turn`` 建账时一律填 ``turn``，于是开局四轴都在冷却里：
    第一回合就改弦等于国策从未被「选择」过，只是被开局随机数拨了一下。
    """
    table = getattr(world, "country_policy", None)
    if table is None:  # pragma: no cover - 容器由 A1 建，理论上恒存在
        table = {}
        setattr(world, "country_policy", table)
    state = table.get(country_id)
    if state is None:
        state = CountryPolicyState()
        table[country_id] = state
    effective = rules if rules is not None else policy_rules(world)
    if effective is not None:
        goal_spec = None
        if state.reign_goal is not None:
            goal_spec = effective.reign_goal(state.reign_goal.goal_id)
        elif effective.default_reign_goal:
            goal_spec = effective.reign_goal(effective.default_reign_goal)
            if goal_spec is not None:
                state.reign_goal = ReignGoal(
                    goal_id=goal_spec.id, stated_turn=int(turn), fulfilled=None
                )
        for axis in effective.axes:
            if axis.id not in state.active and axis.default_option:
                initial = goal_spec.initial_option(axis.id) if goal_spec is not None else ""
                state.active[axis.id] = initial or axis.default_option
                state.changed_turn.setdefault(axis.id, int(turn))
    return state


def declare_reign_goal(
    world: "WorldState",
    country_id: str,
    goal_id: str,
    *,
    turn: int = 0,
    rules: PolicyRules | None = None,
) -> CountryPolicyState:
    """在四轴尚未初始化前立本朝之志，并据此一次性写入四轴初值。

    已经有活动国策后禁止换志：目标只决定**初值**，若中局重写就会绕过改弦
    冷却，等同于凭空获得四次政策变更。
    """
    effective = rules if rules is not None else policy_rules(world)
    if effective is None:
        raise ValueError("cannot declare reign goal without policy rules")
    goal = effective.reign_goal(goal_id)
    if goal is None:
        raise ValueError(f"unknown reign goal {goal_id!r}")
    table = getattr(world, "country_policy", None)
    if table is None:  # pragma: no cover - A1 容器理论上恒存在
        table = {}
        setattr(world, "country_policy", table)
    state = table.get(country_id)
    if state is None:
        state = CountryPolicyState()
        table[country_id] = state
    if state.active:
        current = state.reign_goal.goal_id if state.reign_goal is not None else ""
        if current != goal_id:
            raise ValueError("reign goal cannot change after policy initialization")
        return state
    state.reign_goal = ReignGoal(goal_id=goal.id, stated_turn=int(turn), fulfilled=None)
    for axis in effective.axes:
        state.active[axis.id] = goal.initial_option(axis.id) or axis.default_option
        state.changed_turn[axis.id] = int(turn)
    return state


def active_option(
    rules: PolicyRules, state: CountryPolicyState, axis_id: str
) -> PolicyOption | None:
    """取某轴当前选项；状态里存了个规则包里不存在的选项时返回 ``None``。"""
    axis = rules.axis(axis_id)
    if axis is None:
        return None
    return axis.option(state.active.get(axis_id, "") or axis.default_option)


# ---------------------------------------------------------------- 冷却
def cooldown_turns(axis: PolicyAxis, world: "WorldState") -> int | None:
    """把这条轴的冷却年数换成回合数。未填价返回 ``None``。

    **必须是 ``turns_for()``**（§7.3）：它是「多少年折几回合」的向上取整，
    而 ``per_turn()`` 是「每回合摊多少」的除法——后者会把十年的冷却
    在一回合一年的局里算成十分之一回合，即等于没有冷却。
    """
    if axis.cooldown_years is None:
        return None
    return turns_for(axis.cooldown_years, world)


def cooldown_elapsed(
    axis: PolicyAxis, state: CountryPolicyState, turn: int, world: "WorldState"
) -> bool:
    """这条轴的冷却是否已过。

    冷却年数未填价时返回 ``False``：**读不到门槛就不开门**。B5 之前所有数值
    都是 ``~``，若把「未填价」当成「冷却为零」，未定价的规则包会退化成
    每回合都能改弦——恰好是 §7.6「下限同样重要」警告的那种微操。
    """
    needed = cooldown_turns(axis, world)
    if needed is None:
        return False
    last = int(state.changed_turn.get(axis.id, 0))
    return int(turn) - last >= needed


# ---------------------------------------------------------------- 提及判定
def _mention_terms(
    axis: PolicyAxis, extra_terms: "dict[str, Sequence[str]] | None"
) -> tuple[str, ...]:
    """一条轴的「被提到」算什么：轴 ID、它的选项 ID，外加调用方给的译名。"""
    terms = [axis.id, *axis.option_ids]
    if extra_terms:
        terms.extend(str(t) for t in (extra_terms.get(axis.id) or ()))
    return tuple(t.strip().lower() for t in terms if str(t).strip())


def axis_mentions(
    rules: PolicyRules,
    texts_by_seat: "dict[str, str]",
    *,
    extra_terms: "dict[str, Sequence[str]] | None" = None,
) -> "dict[str, tuple[str, ...]]":
    """[D-179] 逐席判定「这一席本回合提过哪几条轴」。

    §7.3 只写了「至少一位大臣在 MEMO 里提过这条轴」，没写怎么算「提过」。
    本步的口径：**在该席奔报的自由文本里出现轴 ID、任一选项 ID，或调用方
    通过 ``extra_terms`` 传入的译名**（术语词典的 ``policy.<id>.name`` 一族，
    B5 才落地，故此处不硬依赖词典）。

    为何按席位分开返回而不是只返回一个集合：§7.4 的提示词要写「本回合提过
    轴的席位与理由各一行」，得知道是谁提的。

    Args:
        rules: 本局国策规格。
        texts_by_seat: 席位值 -> 该席奔报自由文本的拼接结果。
        extra_terms: 可选。轴 ID -> 额外匹配词（译名）。

    Returns:
        席位值 -> 该席提到的轴 ID（按轴声明顺序）。一条未提的席位不出现。
    """
    out: "dict[str, tuple[str, ...]]" = {}
    for seat, text in (texts_by_seat or {}).items():
        haystack = str(text or "").lower()
        if not haystack:
            continue
        hits = tuple(
            axis.id
            for axis in rules.axes
            if any(term in haystack for term in _mention_terms(axis, extra_terms))
        )
        if hits:
            out[str(seat)] = hits
    return out


def mentioned_axis_ids(
    rules: PolicyRules,
    texts_by_seat: "dict[str, str]",
    *,
    extra_terms: "dict[str, Sequence[str]] | None" = None,
) -> "frozenset[str]":
    """``axis_mentions`` 的并集，直接喂给 :func:`shiftable_axes`。"""
    mentions = axis_mentions(rules, texts_by_seat, extra_terms=extra_terms)
    return frozenset(axis_id for hits in mentions.values() for axis_id in hits)


def shiftable_axes(
    rules: PolicyRules,
    state: CountryPolicyState,
    *,
    turn: int,
    world: "WorldState",
    mentioned_axis_ids: Sequence[str] | set[str] = (),
) -> tuple[PolicyAxis, ...]:
    """本回合允许改弦的轴。§7.3 的**双条件**都要过。

    Args:
        mentioned_axis_ids: 本回合在 MEMO 里被大臣提到过的轴 ID。

    Returns:
        既过了冷却、又被至少一位大臣提过的那些轴，按声明顺序。

    第二个条件（有人提过）不是可选的：它让国策变化源于朝议而不是凭空发生，
    一个没人提过的改弦在叙事上是无源的（§7.3 原话）。
    """
    mentioned = {str(a) for a in mentioned_axis_ids}
    return tuple(
        axis
        for axis in rules.axes
        if axis.id in mentioned and cooldown_elapsed(axis, state, turn, world)
    )


def apply_policy_shift(
    state: CountryPolicyState, axis_id: str, option_id: str, turn: int
) -> None:
    """落一次改弦。只动状态，不产事件——事件由挂钩侧写缓冲。"""
    state.active[axis_id] = option_id
    state.changed_turn[axis_id] = int(turn)
    state.last_shift_turn = int(turn)


# ---------------------------------------------------------------- 改弦解析
@dataclass(frozen=True)
class PolicyShift:
    """一次解析成功的改弦。"""

    axis_id: str
    option_id: str
    reason: str


def parse_policy_shift(
    text: str, rules: PolicyRules, *, allowed_axis_ids: Sequence[str] | None = None
) -> PolicyShift | None:
    """解析改弦极小调用的回应。**任何情况下都不抛异常**（§7.4）。

    Args:
        text: 模型回应全文。
        rules: 本局国策规格，用于校验轴与选项确实存在。
        allowed_axis_ids: 可选。限定只接受这些轴（即本回合过了双条件的轴）；
            ``None`` = 不额外限定。

    Returns:
        解析并校验通过的 :class:`PolicyShift`；
        **空输出 / 垃圾文本 / 非法轴 / 非法选项 / 选了当前已在的选项**
        一律返回 ``None``。

    ``None`` 的含义是「本回合不改弦」，那是完全正常的结果，不是失败：
    不重试、不修补、不计入三波预算。也正因如此这里绝不抛异常——
    一个异常会顺着 UPKEEP 之后的钩子往上冒，把一整回合掀翻。
    """
    if not text:
        return None
    match = POLICY_SHIFT_PATTERN.search(str(text))
    if match is None:
        return None
    axis_id = match.group(1).strip()
    option_id = match.group(2).strip()
    reason = " ".join(match.group(3).split())
    axis = rules.axis(axis_id)
    if axis is None:
        return None
    if allowed_axis_ids is not None and axis_id not in set(allowed_axis_ids):
        return None
    if axis.option(option_id) is None:
        return None
    if len(reason) > SHIFT_REASON_MAX_CHARS:
        reason = reason[:SHIFT_REASON_MAX_CHARS]
    return PolicyShift(axis_id=axis_id, option_id=option_id, reason=reason)


# ---------------------------------------------------------------- 修正项
def policy_modifier_specs(
    rules: PolicyRules, state: CountryPolicyState, *, warnings: list[str] | None = None
) -> tuple[tuple[str, PolicyModifierSpec], ...]:
    """当前四轴各自选项贴出的修正项，附 ``source_id``。

    Returns:
        ``(source_id, spec)`` 对；``source_id`` 形如 ``"<轴>:<选项>"``，
        这样修正栈里一眼能看出这笔加成是哪条轴的哪个选择带来的。
    """
    out: list[tuple[str, PolicyModifierSpec]] = []
    for axis in rules.axes:
        option_id = state.active.get(axis.id, "") or axis.default_option
        option = axis.option(option_id)
        if option is None:
            if warnings is not None:
                warnings.append(WARN_ACTIVE_OPTION_UNKNOWN)
            continue
        for spec in option.modifiers:
            if not spec.priced:
                continue
            out.append((f"{axis.id}:{option.id}", spec))
    return tuple(out)


def legacy_modifier_specs(
    rules: PolicyRules, state: CountryPolicyState
) -> tuple[tuple[str, PolicyModifierSpec], ...]:
    """已获遗产贴出的修正项，附 ``source_id``。

    **永久生效，不随时代过期**（§7.2）：遗产是「走过的路留下的痕迹」，
    所以这里既不看当前时代，也不看获得回合——只要记在 ``legacies`` 里就一直算。

    同一枚遗产重复记账时只取一次：``LegacyMark`` 是一次性、不可失去的（§7.1），
    重复出现只能是上游判定写重了，让它翻倍是静默的数值错误。
    """
    out: list[tuple[str, PolicyModifierSpec]] = []
    seen: set[str] = set()
    for mark in state.legacies:
        if mark.kind in seen:
            continue
        seen.add(mark.kind)
        spec_set = rules.legacy(mark.kind)
        if spec_set is None:
            continue
        for spec in spec_set.modifiers:
            if not spec.priced:
                continue
            out.append((mark.kind, spec))
    return tuple(out)


# ---------------------------------------------------------------- §7.1 和平类遗产
PEACE_CONDITION: str = "peace_years"


def note_peace_progress(
    state: CountryPolicyState, *, turn: int, at_war: bool
) -> None:
    """记一笔和平进度：开战就把和平起点推到本回合，无战则什么都不动。

    反向记（只在开战时写）而不是正向计数，是因为正向计数一旦漏调一回合
    就永久偏小，而「起点 + 当前回合」只要开战那一回合没漏就是准的。
    """
    if at_war:
        state.peace_since_turn = int(turn)


def peace_legacy_note(spec: LegacySpec) -> str:
    """§7.1 要求 ``source_event``「必须是人话」，这里就是那句人话。

    句子里不放遗产 ID也不放译名：前者不是人话，后者得过术语词典（B5）。
    """
    years = getattr(spec, "condition_years", None)
    if years is None:
        return "久未与他国交兵"
    return "连续 %g 年未与他国交兵" % float(years)


def peace_legacies_due(
    rules: PolicyRules,
    state: CountryPolicyState,
    *,
    turn: int,
    world: "WorldState | None" = None,
) -> tuple[LegacySpec, ...]:
    """本回合该颁的和平类遗产（已得的不再出现）。

    未定价（``condition_years`` 为 ``~``）时一枚都不颁——与 §7.6 的冷却同一个
    下限口径：未调参的规则包宁可什么都不发生，也不能开局就白发一堆遗产。
    年数换回合必须走 ``turns_for()``（同 §7.3）。
    """
    out: list[LegacySpec] = []
    for spec in getattr(rules, "legacies", ()) or ():
        if getattr(spec, "condition_type", "") != PEACE_CONDITION:
            continue
        legacy_id = getattr(spec, "id", "") or ""
        if not legacy_id or has_legacy(state, legacy_id):
            continue
        years = getattr(spec, "condition_years", None)
        if years is None or float(years) <= 0.0:
            continue
        if int(turn) - int(state.peace_since_turn) >= turns_for(float(years), world):
            out.append(spec)
    return tuple(out)


def has_legacy(state: CountryPolicyState, legacy_id: str) -> bool:
    """是否已得某枚遗产。"""
    return any(mark.kind == legacy_id for mark in state.legacies)


def award_legacy(
    state: CountryPolicyState, legacy_id: str, *, turn: int, note: str
) -> LegacyMark | None:
    """记一枚遗产。已有则返回 ``None``（一次性、不可重复）。

    ``note`` 就是 §7.1 要求的 ``source_event``「必须是人话」那一位：
    它会原样进纪要，所以这里不做任何编码化处理。
    """
    if has_legacy(state, legacy_id):
        return None
    mark = LegacyMark(kind=legacy_id, turn=int(turn), note=note)
    state.legacies.append(mark)
    return mark


REIGN_GOAL_TREASURY = "treasury_at_least"
REIGN_GOAL_PEACE = "peace_years"
REIGN_GOAL_REGION = "region_controlled"
REIGN_GOAL_ALLIES = "allies_at_least"


def evaluate_reign_goals(
    world: "WorldState", turn: int, rules: PolicyRules | None = None
) -> tuple[object, ...]:
    """仅在最终回合机械结算各国本朝之志，并幂等写入中立容器（D-215）。

    返回值刻意标成中立对象序列：具体 DTO 由 ``domain.civ`` 拥有，计分层只读
    ``world.reign_goal_results``，不需要也不允许 import 本模块。
    """
    if int(turn) < int(getattr(world.simulation, "max_turns", 0) or 0):
        return ()
    effective = rules if rules is not None else policy_rules(world)
    if effective is None:
        return ()
    from app.domain.civ import ReignGoalResult
    from app.domain.enums import TreatyType

    table = getattr(world, "reign_goal_results", None)
    if table is None:
        table = {}
        world.reign_goal_results = table
    out: list[ReignGoalResult] = []
    span = float(getattr(world, "turn_span_years", 1.0) or 1.0)
    for country_id in sorted(getattr(world, "countries", None) or {}):
        state = ensure_policy_state(world, country_id, turn=turn, rules=effective)
        goal = state.reign_goal
        if goal is None or not goal.goal_id:
            continue
        spec = effective.reign_goal(goal.goal_id)
        if spec is None:
            continue
        existing = table.get(country_id)
        if (
            existing is not None
            and existing.goal_id == goal.goal_id
            and int(existing.evaluated_turn) == int(turn)
        ):
            goal.fulfilled = bool(existing.fulfilled)
            out.append(existing)
            continue

        metric = str(spec.condition_type or "unknown")
        target = float(spec.target_value or 0.0)
        actual = 0.0
        if metric == REIGN_GOAL_TREASURY:
            actual = float(getattr(world.countries[country_id], "treasury", 0) or 0)
        elif metric == REIGN_GOAL_PEACE:
            actual = max(0.0, (int(turn) - int(state.peace_since_turn)) * span)
        elif metric == REIGN_GOAL_REGION:
            target = 1.0
            region = (getattr(world, "regions", None) or {}).get(spec.target_id)
            holder = (
                getattr(region, "controller_country_id", None)
                or getattr(region, "owner_country_id", None)
            ) if region is not None else None
            actual = 1.0 if holder == country_id else 0.0
        elif metric == REIGN_GOAL_ALLIES:
            partners: set[str] = set()
            for agreement in (getattr(world, "agreements", None) or {}).values():
                if not agreement.active or agreement.type is not TreatyType.ALLIANCE:
                    continue
                if country_id in agreement.parties:
                    partners.update(p for p in agreement.parties if p != country_id)
            actual = float(len(partners))
        fulfilled = metric in {
            REIGN_GOAL_TREASURY,
            REIGN_GOAL_PEACE,
            REIGN_GOAL_REGION,
            REIGN_GOAL_ALLIES,
        } and actual >= target
        result = ReignGoalResult(
            country_id=country_id,
            goal_id=goal.goal_id,
            evaluated_turn=int(turn),
            fulfilled=bool(fulfilled),
            metric=metric,
            actual=float(actual),
            target=float(target),
        )
        goal.fulfilled = result.fulfilled
        table[country_id] = result
        out.append(result)
    return tuple(out)


__all__ = [
    "MINISTER_SEATS",
    "POLICY_AXIS_COUNT",
    "POLICY_SHIFT_PATTERN",
    "SHIFT_REASON_MAX_CHARS",
    "WARN_ACTIVE_OPTION_UNKNOWN",
    "WARN_COOLDOWN_UNSET",
    "PEACE_CONDITION",
    "note_peace_progress",
    "peace_legacies_due",
    "peace_legacy_note",
    "WARN_LEGACY_CONDITION_UNKNOWN",
    "WARN_MODIFIER_KIND_UNKNOWN",
    "WARN_MODIFIER_MALFORMED",
    "WARN_MODIFIER_SCOPE_UNSUPPORTED",
    "WARN_RULESET_UNPRICED",
    "CountryPolicyState",
    "LegacyMark",
    "LegacySpec",
    "PolicyAxis",
    "PolicyModifierSpec",
    "PolicyOption",
    "PolicyRules",
    "ReignGoalSpec",
    "PolicyShift",
    "ReignGoal",
    "active_option",
    "apply_policy_shift",
    "award_legacy",
    "axis_mentions",
    "clear_policy_rules_cache",
    "cooldown_elapsed",
    "cooldown_turns",
    "declare_reign_goal",
    "evaluate_reign_goals",
    "ensure_policy_state",
    "has_legacy",
    "legacy_modifier_specs",
    "mentioned_axis_ids",
    "parse_policy_rules",
    "parse_policy_shift",
    "policy_modifier_specs",
    "policy_rules",
    "policy_state",
    "shiftable_axes",
]
