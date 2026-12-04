"""科技与时代状态与规则读取。**B 方独占文件**。

A1 只建空容器（``CountryTechState`` 四个字段），B2 在此填机制 11 的全部纯逻辑：
``tech.yaml`` 的解析、可研清单、研究点推进、时代跃迁判定、落后追赶幅度、
以及设施解锁门的判据。

三条纪律：

* **时代 ID 是字串，不是枚举**（冻结契约 §4.1）：一律取 ``tech.yaml`` 的
  ``eras[].id``。本文件（连注释）里不出现任何具体时代名——换一包规则
  就该换一条时间线。
* **只加不改**（§4.2）：A1 冻结的 ``era`` / ``research_points`` / ``unlocked`` /
  ``current_focus`` 四个字段名与含义原样保留；B2 只新增 ``era_entered_turn``
  与 ``progress`` 两个字段（[自行决断 D-169]）。
* **本文件不碰世界层数值**：产出只有「状态 + 规格 + 判定」。修正项由
  ``engine/modifier_providers_court.py`` 翻成 ``Modifier``，研究点结算由
  ``engine/civ_court_hooks.py`` 在 UPKEEP ⑥ 调用；两者都只经修正栈生效。

缺值（``~``）的统一口径：``tech.yaml`` 在 B5 调参前数值全空，因此本模块
**一律把缺值当「该项此刻不可用」并附一条告警**，绝不抛错、绝不静默当零
（[自行决断 D-170]）。唯一的例外是 ``UNWIRED_KINDS``：那是规则包写错了
修正种类，属于必须当场炸掉的作者错误。
"""
from __future__ import annotations

from dataclasses import dataclass, field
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


class CountryTechState(BaseModel):
    """一国的科技与时代状态。类名与前四个字段由契约 §4.2 冻结。

    ``era`` 缺省为空串：兼容模式（``ruleset_id == ""``）下没有规则包，也就
    没有合法的时代 ID 可填；给一个假默认值会让旧存档看起来像已经选过时代。

    B2 新增两位（[自行决断 D-169]，均带默认值，旧快照缺键不会反序列化失败）：

    * ``era_entered_turn``：进入当前时代的回合号。时代门槛里的「至少驻留
      多少年」必须有它才算得出来；施工文档 B §4.1 列了这一位，A1 的空桩没建。
    * ``progress``：科技 ID -> 已积累研究点。契约 §4.1 的字段清单里叫
      ``progress``，与 A1 已有的 ``research_points``（**未投出的点数池**，
      承接完成时的溢出）分工不同，两者都保留。

    A1 的 ``unlocked`` 就是文档 B §4.1 里的 ``completed``（已成科技），
    ``current_focus`` 就是 ``focus``：同义不同名，以代码为准不改名。
    """

    model_config = ConfigDict(extra="forbid")

    era: str = ""  # tech.yaml 的 eras[].id；空串 = 未启用
    era_entered_turn: int = Field(default=0, ge=0)
    research_points: float = Field(default=0.0, ge=0.0)
    unlocked: list[str] = Field(default_factory=list)  # 已解锁的科技 ID
    current_focus: str = ""  # RESEARCH_FOCUS 裁定的科技 ID；空串 = NONE
    progress: dict[str, float] = Field(default_factory=dict)


class TechRulesError(RulesetError):
    """``tech.yaml`` 写错到无法解释的程度（目前只有未接线修正种类一种）。"""


# ---------------------------------------------------------------- 告警码
# 全部走「一次退化一条告警」：不许静默，也不许为同一件事刷两条。
WARN_FOCUS_UNKNOWN = "RESEARCH_FOCUS_UNKNOWN"
WARN_FOCUS_PREREQ_UNMET = "RESEARCH_FOCUS_PREREQ_UNMET"
WARN_FOCUS_ALREADY_DONE = "RESEARCH_FOCUS_ALREADY_COMPLETED"
WARN_FOCUS_COST_UNSET = "RESEARCH_FOCUS_COST_UNSET"
WARN_FOCUS_NO_CANDIDATE = "RESEARCH_FOCUS_NO_CANDIDATE"
WARN_DEFAULT_FOCUS_UNAVAILABLE = "RESEARCH_DEFAULT_FOCUS_UNAVAILABLE"
WARN_ERA_MIN_YEARS_UNSET = "ERA_MIN_YEARS_UNSET"
WARN_ERA_TOPPED_OUT = "ERA_TOPPED_OUT"
WARN_TECH_ERA_UNKNOWN = "TECH_ERA_UNKNOWN"
WARN_MODIFIER_MALFORMED = "TECH_MODIFIER_MALFORMED"
WARN_MODIFIER_KIND_UNKNOWN = "TECH_MODIFIER_KIND_UNKNOWN"
WARN_MODIFIER_SCOPE_UNSUPPORTED = "TECH_MODIFIER_SCOPE_UNSUPPORTED"
WARN_CATCHUP_UNSET = "RESEARCH_CATCHUP_UNSET"
WARN_RESEARCH_GOLD_RATE_UNPRICED = "RESEARCH_GOLD_RATE_UNPRICED"
# 整份规则包一门科技的 cost 都没填（B5 之前的正常状态）。此时逐国逐回合报
# RESEARCH_FOCUS_NO_CANDIDATE 只会把日志刷满而不多给一点信息，故收敛成
# 每回合每局一条（[自行决断 D-175]）。
WARN_RULESET_UNPRICED = "TECH_RULESET_UNPRICED"

# 军事相关科技的标记。军务大臣只看得到带这个标记的进度（§9.2 的可见性切分），
# 判据放在规则包里而不是代码里——代码不许按 ID 猜哪门科技算军事。
MILITARY_TAG = "military"

# 落后追赶修正的 source_id。中立字串，不含任何时代名。
CATCHUP_SOURCE_ID = "RESEARCH_CATCHUP"

_SUPPORTED_SCOPES = (ModifierScope.WORLD, ModifierScope.COUNTRY)


# ---------------------------------------------------------------- 规格
@dataclass(frozen=True)
class ModifierSpec:
    """规则包里的一条修正声明（还没绑到具体国家）。"""

    kind: ModifierKind
    add: float = 0.0
    mul: float = 1.0
    scope: ModifierScope = ModifierScope.COUNTRY


@dataclass(frozen=True)
class TechSpec:
    """一门科技。``cost is None`` = 规则包还没填价（B5 前的常态）。"""

    id: str
    era: str = ""
    prereqs: tuple[str, ...] = ()
    cost: float | None = None
    modifiers: tuple[ModifierSpec, ...] = ()
    unlocks: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()

    @property
    def is_military(self) -> bool:
        return MILITARY_TAG in self.tags


@dataclass(frozen=True)
class EraSpec:
    """一个时代。``min_years is None`` = 门槛年数还没填，跃迁一律不成立。"""

    id: str
    order: int
    requires_techs: tuple[str, ...] = ()
    min_years: float | None = None
    modifiers: tuple[ModifierSpec, ...] = ()


@dataclass(frozen=True)
class CatchupSpec:
    """落后追赶：每落后一个时代序号给 RESEARCH_RATE 的加成。"""

    add_per_era_behind: float | None = None
    mul_per_era_behind: float | None = None
    max_eras_behind: int | None = None

    @property
    def is_configured(self) -> bool:
        return self.add_per_era_behind is not None or self.mul_per_era_behind is not None


@dataclass(frozen=True)
class TechRules:
    """``tech.yaml`` 解析结果。只读，可跨回合缓存。"""

    eras: tuple[EraSpec, ...] = ()
    techs: tuple[TechSpec, ...] = ()
    default_focus: str = ""
    # D-214：新增研究点同时消费金币；缺值/非正值不得退回免费科研。
    research_gold_per_point: float | None = None
    catchup: CatchupSpec = field(default_factory=CatchupSpec)
    warnings: tuple[str, ...] = ()

    def era(self, era_id: str) -> EraSpec | None:
        for spec in self.eras:
            if spec.id == era_id:
                return spec
        return None

    def tech(self, tech_id: str) -> TechSpec | None:
        for spec in self.techs:
            if spec.id == tech_id:
                return spec
        return None

    def first_era(self) -> EraSpec | None:
        return self.eras[0] if self.eras else None

    def next_era(self, era_id: str) -> EraSpec | None:
        """序号严格大于当前时代的最小那一个。**一回合只跃一级的根据就在这里。**"""
        cur = self.era(era_id)
        base = cur.order if cur is not None else -1
        later = [e for e in self.eras if e.order > base]
        return later[0] if later else None

    def era_order(self, era_id: str) -> int:
        spec = self.era(era_id)
        if spec is not None:
            return spec.order
        first = self.first_era()
        return first.order if first is not None else 0


# ---------------------------------------------------------------- 解析
def _as_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _as_int(raw: Any) -> int | None:
    value = _as_float(raw)
    return None if value is None else int(value)


def _as_id_tuple(raw: Any) -> tuple[str, ...]:
    """``[~]`` / ``~`` / 单个字串 / 列表统一收成去重后的字典序元组。"""
    if raw is None:
        return ()
    items: Sequence[Any] = raw if isinstance(raw, (list, tuple)) else [raw]
    out = {str(x).strip() for x in items if x is not None and str(x).strip()}
    return tuple(sorted(out))


def _parse_modifier(raw: Any) -> tuple[ModifierSpec | None, tuple[str, ...]]:
    if raw is None:
        # ``modifiers: [~]`` 是 B5 前的合法占位，不算错，也不告警。
        return None, ()
    if not isinstance(raw, Mapping):
        return None, (WARN_MODIFIER_MALFORMED,)
    kind_raw = str(raw.get("kind", "")).strip()
    try:
        kind = ModifierKind(kind_raw)
    except ValueError:
        return None, (WARN_MODIFIER_KIND_UNKNOWN,)
    if kind in UNWIRED_KINDS:
        # §十五 验收：未接线的两种修正出现在 tech.yaml 里即报错，
        # 否则会写出「看起来生效、其实无人消费」的平衡数值。
        raise TechRulesError(
            f"tech.yaml declares unwired modifier kind {kind.value}"
        )
    scope_raw = str(raw.get("scope", ModifierScope.COUNTRY.value) or "").strip()
    try:
        scope = ModifierScope(scope_raw)
    except ValueError:
        return None, (WARN_MODIFIER_SCOPE_UNSUPPORTED,)
    if scope not in _SUPPORTED_SCOPES:
        # 时代与科技是国家级的（G-5）；REGION / CELL 作用域无处绑 scope_id。
        return None, (WARN_MODIFIER_SCOPE_UNSUPPORTED,)
    add = _as_float(raw.get("add"))
    mul = _as_float(raw.get("mul"))
    if add is None and mul is None:
        # 数值待 B5：占位条目不生效，但也不是错。
        return None, ()
    return (
        ModifierSpec(
            kind=kind,
            add=0.0 if add is None else add,
            mul=1.0 if mul is None else mul,
            scope=scope,
        ),
        (),
    )


def _parse_modifiers(raw: Any) -> tuple[tuple[ModifierSpec, ...], tuple[str, ...]]:
    if raw is None:
        return (), ()
    items: Sequence[Any] = raw if isinstance(raw, (list, tuple)) else [raw]
    specs: list[ModifierSpec] = []
    warnings: list[str] = []
    for item in items:
        spec, warns = _parse_modifier(item)
        if spec is not None:
            specs.append(spec)
        warnings.extend(warns)
    return tuple(specs), tuple(warnings)


def parse_tech_rules(section: Mapping[str, Any] | None) -> TechRules:
    """把 ``tech.yaml`` 的 ``tech:`` 段解析成只读规格。

    输入：合并后的规则包 ``tech`` 段（``None`` / 空表都合法，代表本包没有科技层）。
    输出：``TechRules``；缺值一律落成 ``None`` + 告警，不抛错。
    异常：``TechRulesError``——规则包声明了未接线的修正种类。
    """
    if not isinstance(section, Mapping) or not section:
        return TechRules()

    warnings: list[str] = []

    eras: list[EraSpec] = []
    raw_eras = section.get("eras") or []
    if isinstance(raw_eras, (list, tuple)):
        for index, raw in enumerate(raw_eras):
            if not isinstance(raw, Mapping):
                continue
            era_id = str(raw.get("id", "")).strip()
            if not era_id:
                continue
            requires = raw.get("unlock_requires") or {}
            requires = requires if isinstance(requires, Mapping) else {}
            mods, mod_warns = _parse_modifiers(raw.get("modifiers"))
            warnings.extend(mod_warns)
            order = _as_int(raw.get("order"))
            eras.append(EraSpec(
                id=era_id,
                order=index if order is None else order,
                requires_techs=_as_id_tuple(requires.get("techs")),
                min_years=_as_float(requires.get("min_years")),
                modifiers=mods,
            ))
    eras.sort(key=lambda e: (e.order, e.id))
    era_ids = {e.id for e in eras}

    techs: list[TechSpec] = []
    raw_techs = section.get("techs") or []
    if isinstance(raw_techs, (list, tuple)):
        for raw in raw_techs:
            if not isinstance(raw, Mapping):
                continue
            tech_id = str(raw.get("id", "")).strip()
            if not tech_id:
                continue
            era_id = str(raw.get("era", "") or "").strip()
            if era_id and era_id not in era_ids:
                warnings.append(WARN_TECH_ERA_UNKNOWN)
            mods, mod_warns = _parse_modifiers(raw.get("modifiers"))
            warnings.extend(mod_warns)
            techs.append(TechSpec(
                id=tech_id,
                era=era_id,
                prereqs=_as_id_tuple(raw.get("prereqs")),
                cost=_as_float(raw.get("cost")),
                modifiers=mods,
                unlocks=_as_id_tuple(raw.get("unlocks")),
                tags=_as_id_tuple(raw.get("tags")),
            ))
    techs.sort(key=lambda t: t.id)

    raw_catchup = section.get("research_catchup") or {}
    raw_catchup = raw_catchup if isinstance(raw_catchup, Mapping) else {}
    catchup = CatchupSpec(
        add_per_era_behind=_as_float(raw_catchup.get("add_per_era_behind")),
        mul_per_era_behind=_as_float(raw_catchup.get("mul_per_era_behind")),
        max_eras_behind=_as_int(raw_catchup.get("max_eras_behind")),
    )

    research_gold_per_point = _as_float(section.get("research_gold_per_point"))
    if research_gold_per_point is None or research_gold_per_point <= 0.0:
        research_gold_per_point = None
        warnings.append(WARN_RESEARCH_GOLD_RATE_UNPRICED)

    return TechRules(
        eras=tuple(eras),
        techs=tuple(techs),
        default_focus=str(section.get("default_focus", "") or "").strip(),
        research_gold_per_point=research_gold_per_point,
        catchup=catchup,
        warnings=tuple(sorted(set(warnings))),
    )


_TECH_RULES_CACHE: dict[str, TechRules] = {}


def clear_tech_rules_cache() -> None:
    """清缓存。规则包在一局里不变，只有测试与换包需要它。"""
    _TECH_RULES_CACHE.clear()


def tech_rules(world: "WorldState") -> TechRules | None:
    """取本局的科技规格；兼容模式或规则包读不到时返回 ``None``。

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
    cached = _TECH_RULES_CACHE.get(key)
    if cached is None:
        cached = parse_tech_rules(getattr(ruleset, "tech", None))
        _TECH_RULES_CACHE[key] = cached
    return cached


# ---------------------------------------------------------------- 状态访问
def tech_state(world: "WorldState", country_id: str) -> CountryTechState | None:
    """只读取，不创建。没有就是没有——渲染层用这个。"""
    return (getattr(world, "country_tech", None) or {}).get(country_id)


def ensure_tech_state(
    world: "WorldState", country_id: str, *, turn: int, rules: TechRules | None = None
) -> CountryTechState:
    """取一国科技状态，缺则按规则包的首个时代建账。

    首建不算「跃迁」：不发事件、不进纪要——一局开始时人人都在最早的时代，
    那不是新闻。
    """
    container = world.country_tech
    state = container.get(country_id)
    if state is None:
        state = CountryTechState()
        container[country_id] = state
    if not state.era and rules is not None:
        first = rules.first_era()
        if first is not None:
            state.era = first.id
            state.era_entered_turn = max(0, int(turn))
    return state


# ---------------------------------------------------------------- 可研清单

def has_priced_techs(rules: TechRules) -> bool:
    """规则包里是否至少有一门科技填了 ``cost``。

    False 表示科技层还没调参（B5 之前的正常状态），不是数据损坏。调用方据此把
    「无可研项」收敛成一条整局告警，而不是逐国刷同一条。
    """
    return any(t.cost is not None for t in rules.techs)


def prereqs_met(spec: TechSpec, state: CountryTechState) -> bool:
    done = set(state.unlocked)
    return all(pid in done for pid in spec.prereqs)


def researchable_ids(rules: TechRules, state: CountryTechState) -> tuple[str, ...]:
    """当前可研科技 ID（字典序）。

    四条门槛：所属时代序号不超过本国当前时代、前置全成、自己没成、
    **价钱已填**。最后一条是 D-170 的直接后果：没填价的科技投不进点数，
    与其让它出现在可研清单里骗内政大臣，不如不列。
    """
    if not rules.techs:
        return ()
    ceiling = rules.era_order(state.era)
    done = set(state.unlocked)
    out = [
        spec.id
        for spec in rules.techs
        if spec.id not in done
        and spec.cost is not None
        and spec.era
        and rules.era(spec.era) is not None
        and rules.era_order(spec.era) <= ceiling
        and prereqs_met(spec, state)
    ]
    return tuple(sorted(out))


def resolve_focus(
    rules: TechRules, state: CountryTechState
) -> tuple[str, tuple[str, ...]]:
    """裁定本回合的研究方向，返回 ``(科技 ID, 告警码)``。

    ``RESEARCH_FOCUS`` 的三种退化（施工文档 B §6.2）各出一条告警，且都
    **落回规则包声明的默认优先项**，绝不静默丢点数：
    未知 ID / 前置未满足 / 已经研完。第四种是价钱未填（D-170）。
    空字串（NONE）是合法输入，不算退化、不出告警。
    """
    warnings: list[str] = []
    requested = (state.current_focus or "").strip()
    if requested:
        spec = rules.tech(requested)
        if spec is None:
            warnings.append(WARN_FOCUS_UNKNOWN)
        elif requested in set(state.unlocked):
            warnings.append(WARN_FOCUS_ALREADY_DONE)
        elif not prereqs_met(spec, state):
            warnings.append(WARN_FOCUS_PREREQ_UNMET)
        elif spec.cost is None:
            warnings.append(WARN_FOCUS_COST_UNSET)
        else:
            return requested, ()

    available = researchable_ids(rules, state)
    if rules.default_focus and rules.default_focus in available:
        return rules.default_focus, tuple(warnings)
    if rules.default_focus:
        warnings.append(WARN_DEFAULT_FOCUS_UNAVAILABLE)
    if available:
        # 默认项也不可用时取可研清单的字典序首项：确定性优先于「聪明」。
        return available[0], tuple(warnings)
    warnings.append(WARN_FOCUS_NO_CANDIDATE)
    return "", tuple(warnings)


# ---------------------------------------------------------------- 研究推进
@dataclass(frozen=True)
class ResearchOutcome:
    """一国一回合的研究结算结果。"""

    focus: str = ""
    points_available: float = 0.0
    completed: tuple[str, ...] = ()
    carried: float = 0.0
    warnings: tuple[str, ...] = ()


def advance_research(
    rules: TechRules, state: CountryTechState, points: float
) -> ResearchOutcome:
    """把本回合的研究点投进当前方向；**就地修改** ``state``。

    ``research_points`` 是未投出的点数池：上一回合完成时的溢出留在里面，
    本回合与新点数一起投出（施工文档 B §6.2 的「溢出结转下一项」）。
    一回合最多完成当前这一门；再有溢出继续留池，下一回合接着投——
    这样长局里不会出现一回合连成五门的暴走（[自行决断 D-171]）。
    """
    pool = max(0.0, float(state.research_points)) + max(0.0, float(points))
    focus, warnings = resolve_focus(rules, state)
    state.current_focus = focus
    if not focus:
        # 没有可投的方向：点数留池，一分不丢。
        state.research_points = pool
        return ResearchOutcome(
            focus="", points_available=pool, carried=pool, warnings=warnings
        )

    spec = rules.tech(focus)
    cost = None if spec is None else spec.cost
    progressed = float(state.progress.get(focus, 0.0)) + pool
    if cost is not None and progressed >= cost:
        state.unlocked = sorted(set(state.unlocked) | {focus})
        state.progress.pop(focus, None)
        state.research_points = max(0.0, progressed - cost)
        state.current_focus = ""
        return ResearchOutcome(
            focus=focus,
            points_available=pool,
            completed=(focus,),
            carried=state.research_points,
            warnings=warnings,
        )

    state.progress[focus] = progressed
    state.research_points = 0.0
    return ResearchOutcome(
        focus=focus, points_available=pool, carried=0.0, warnings=warnings
    )


# ---------------------------------------------------------------- 时代跃迁
def era_transition_candidate(
    rules: TechRules,
    state: CountryTechState,
    world: "WorldState",
    turn: int,
) -> tuple[EraSpec | None, tuple[str, ...]]:
    """本回合能否跃迁，以及跃到哪一个时代。

    只看**下一级**（``next_era``），所以一回合至多跃一级；两条门槛
    都得过：关键科技集合已全成、在当前时代驻留够 ``min_years`` 年。
    年数一律经 ``turns_for()`` 换算成回合（上取整、至少 1），不手算跨度。
    """
    current = rules.era(state.era) or rules.first_era()
    if current is None:
        return None, ()
    nxt = rules.next_era(current.id)
    if nxt is None:
        return None, (WARN_ERA_TOPPED_OUT,)
    if not set(nxt.requires_techs) <= set(state.unlocked):
        return None, ()
    if nxt.min_years is None:
        return None, (WARN_ERA_MIN_YEARS_UNSET,)
    if int(turn) - int(state.era_entered_turn) < turns_for(nxt.min_years, world):
        return None, ()
    return nxt, ()


def apply_era_transition(state: CountryTechState, era: EraSpec, turn: int) -> str:
    """迁入新时代，返回原时代 ID。不可逆：只往前写，不提供回退路径。"""
    previous = state.era
    state.era = era.id
    state.era_entered_turn = max(0, int(turn))
    return previous


def max_era_order(rules: TechRules, world: "WorldState") -> int:
    """全世界最高时代序号。**只出这一个标量**（§6.4：不得泄漏是谁）。"""
    container = getattr(world, "country_tech", None) or {}
    orders = [
        rules.era_order(s.era)
        for s in container.values()
        if getattr(s, "era", "") and rules.era(s.era) is not None
    ]
    if not orders:
        first = rules.first_era()
        return first.order if first is not None else 0
    return max(orders)


def eras_behind(rules: TechRules, state: CountryTechState, world: "WorldState") -> int:
    """本国落后最高时代几级（不小于 0，按规则包上限截断）。"""
    behind = max_era_order(rules, world) - rules.era_order(state.era)
    behind = max(0, behind)
    cap = rules.catchup.max_eras_behind
    if cap is not None:
        behind = min(behind, max(0, cap))
    return behind


def catchup_modifier_spec(
    rules: TechRules, behind: int
) -> tuple[ModifierSpec | None, tuple[str, ...]]:
    """落后追赶给 ``RESEARCH_RATE`` 的那一条修正。

    落后 0 级 -> 无修正（也不告警：领先者不需要补贴）。
    曲线数值未填 -> 无修正 + 一条告警（等 B5）。
    """
    if behind <= 0:
        return None, ()
    spec = rules.catchup
    if not spec.is_configured:
        return None, (WARN_CATCHUP_UNSET,)
    add = 0.0 if spec.add_per_era_behind is None else spec.add_per_era_behind * behind
    mul = (
        1.0
        if spec.mul_per_era_behind is None
        else (1.0 + spec.mul_per_era_behind * behind)
    )
    return (
        ModifierSpec(
            kind=ModifierKind.RESEARCH_RATE,
            add=add,
            mul=mul,
            scope=ModifierScope.COUNTRY,
        ),
        (),
    )


# ---------------------------------------------------------------- 解锁门
def facility_unlocked(rules: TechRules, state: CountryTechState, facility: str) -> bool:
    """该设施此刻是否解锁。

    判据：规则包里**没有任何**科技声明解锁它 -> 本来就不需要门（返回 True）；
    有 -> 至少一门已成才算解锁。未登记即全开，与 ``is_facility_unlocked``
    的「没有门就一路通行」同向（§6.3：那是全开，不是退化）。
    """
    target = str(getattr(facility, "value", facility))
    gatekeepers = [t for t in rules.techs if target in t.unlocks]
    if not gatekeepers:
        return True
    done = set(state.unlocked)
    return any(t.id in done for t in gatekeepers)


__all__ = [
    "CATCHUP_SOURCE_ID",
    "CatchupSpec",
    "CountryTechState",
    "EraSpec",
    "MILITARY_TAG",
    "ModifierSpec",
    "ResearchOutcome",
    "TechRules",
    "TechRulesError",
    "TechSpec",
    "WARN_CATCHUP_UNSET",
    "WARN_RULESET_UNPRICED",
    "WARN_DEFAULT_FOCUS_UNAVAILABLE",
    "WARN_ERA_MIN_YEARS_UNSET",
    "WARN_ERA_TOPPED_OUT",
    "WARN_FOCUS_ALREADY_DONE",
    "WARN_FOCUS_COST_UNSET",
    "WARN_FOCUS_NO_CANDIDATE",
    "WARN_FOCUS_PREREQ_UNMET",
    "WARN_FOCUS_UNKNOWN",
    "WARN_MODIFIER_KIND_UNKNOWN",
    "WARN_MODIFIER_MALFORMED",
    "WARN_MODIFIER_SCOPE_UNSUPPORTED",
    "WARN_RESEARCH_GOLD_RATE_UNPRICED",
    "WARN_TECH_ERA_UNKNOWN",
    "advance_research",
    "apply_era_transition",
    "catchup_modifier_spec",
    "clear_tech_rules_cache",
    "ensure_tech_state",
    "era_transition_candidate",
    "eras_behind",
    "facility_unlocked",
    "has_priced_techs",
    "max_era_order",
    "parse_tech_rules",
    "prereqs_met",
    "researchable_ids",
    "resolve_focus",
    "tech_rules",
    "tech_state",
]
