"""朝廷层的三个挂钩点。**B 方独占文件**。

A1 只建空桩（三个函数均返回 ``None``），之后 A 一行不再动（冻结契约 §2.3 / §12）。

**为何空桩必须由 A1 交**（文档 A §12 第 7 条）：十个挂钩点要一次性插进
``turn_orchestrator.py``，之后该文件对**双方**冻结。如果 B 的钩子留到 B2 再建，
B 就得回头改编排器——而那是本步最容易出现两侧同时修改的一个文件。
所以这里的**函数名与参数表就是接口本身**，B 只填函数体，不改名、不动参数。

调用位置（文档 A §〇 的回合图，逐字）：
  UPKEEP ⑥        -> ``run_court_upkeep_hook``（科技、时代、冷却、账目衰减）
  DECISION 三波之后 ⑦ -> ``maybe_run_policy_shift``（国策改弦的独立极小调用）
  AFTERMATH ②     -> ``run_court_aftermath_hook``

一条时序铁律（冻结契约 §4.4）：A 的 ``apply_civ_allocation`` **必须排在**
``maybe_run_policy_shift`` **之前**。因为拨付读的是本回合的君主裁断，而国策改弦会
改变下一回合的修正栈；反过来排会让本回合的拨付提前吃到下回合的国策。
该次序已写进编排器，B **不得**在本文件里反过来调用 A 的钩子来绕开它。

B2 填的是 UPKEEP ⑥ 里的科技与时代那两件（机制 11）：

1. 研究点 = 国家工业产出 × ``research_share`` × ``RESEARCH_RATE`` 修正，
   全部投入当前研究方向；
2. 关键科技集合 + 驻留年数两条门槛都过且不可逆地迁入下一时代，
   **一回合至多跃一级**。

两个取数纪律：工业产出只走 ``domain/civ.country_yield_summary()``（契约 §5.5 的
唯一入口）；修正栈只走 ``turn_modifiers(world, turn)`` + ``resolve_for_world()``，
**绝不重新 ``collect_modifiers()``**（那会把一回合一次的缓存变成每国一次）。

结构化事件去哪里：本钩子的签名返回 ``None``（已冻结），拿不到事件流的
``sequence``，也不得去改编排器。因此时代跃迁的结构化记录写进本模块的
**按局按回合缓冲**，由纪要构建（``engine/court_minutes.py``）在同一回合内取走，
写进纪要第 1 段（[自行决断 D-173]）。缓冲只保留最新一回合，不随局长增长。
"""
from __future__ import annotations

import logging
import math
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.agents.llm_gateway import LLM_ROLE_MINISTER
from app.domain.civ import country_yield_summary
from app.domain.court import CourtSeat
from app.domain.court_memos import InteriorMemo
from app.domain.court_ruleset import civ_enabled, court_ruleset
from app.domain.modifiers import (
    ModifierKind, ModifierScope, resolve_for_world, turn_modifiers,
)
from app.domain.legacy_policy import (
    award_legacy,
    has_legacy,
    note_peace_progress,
    peace_legacies_due,
    peace_legacy_note,
    SHIFT_REASON_MAX_CHARS,
    active_option,
    apply_policy_shift,
    axis_mentions,
    ensure_policy_state,
    evaluate_reign_goals,
    parse_policy_shift,
    policy_rules,
    shiftable_axes,
)
from app.domain.tech import (
    WARN_FOCUS_NO_CANDIDATE,
    WARN_RESEARCH_GOLD_RATE_UNPRICED,
    WARN_RULESET_UNPRICED,
    advance_research,
    apply_era_transition,
    ensure_tech_state,
    era_transition_candidate,
    has_priced_techs,
    resolve_focus,
    tech_rules,
)
from app.domain.relations_ledger import (
    LedgerEntry, LedgerKind,
    WARN_RULESET_UNPRICED as WARN_LEDGER_RULESET_UNPRICED,
    append_ledger_entry, decay_relation_ledgers, ledger_rules,
    mark_fulfilled_promises, settle_due_promises,
)
from app.engine.modifier_providers_court import ensure_court_facility_gate

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.execution import ExecutionContext
    from app.domain.world import WorldState

log = logging.getLogger(__name__)

# 时代跃迁的事件类型名。``civ.*`` 前缀与世界层的文明事件同一族，
# 便于前端与计分按域筛。
ERA_ADVANCED_EVENT_TYPE: str = "civ.era_advanced"


@dataclass(frozen=True)
class EraTransitionNote:
    """一次时代跃迁的结构化记录。

    它同时是两件东西：纪要第 1 段要渲的那条事实，以及（``payload``）
    未来接进事件流时直接可用的载荷。**里面只有 ID，没有译名**：
    译名是呈现层的事，要过术语词典。
    """

    country_id: str
    turn: int
    from_era: str
    to_era: str

    @property
    def event_type(self) -> str:
        return ERA_ADVANCED_EVENT_TYPE

    @property
    def payload(self) -> dict[str, object]:
        return {
            "country_id": self.country_id,
            "turn": self.turn,
            "from_era": self.from_era,
            "to_era": self.to_era,
        }


# 按局 ID 存一份「最新回合」的记录。值的形状：(turn, {country_id: note})。
_ERA_NOTES: dict[str, tuple[int, dict[str, EraTransitionNote]]] = {}
_UPKEEP_WARNINGS: dict[str, tuple[int, dict[str, tuple[str, ...]]]] = {}


@dataclass(frozen=True)
class LedgerChangeNote:
    turn: int
    pair_key: str
    entry_id: str
    kind: LedgerKind
    cause: str
    from_country_id: str
    to_country_id: str
    summary: str


_LEDGER_NOTES: dict[str, tuple[int, dict[str, tuple[LedgerChangeNote, ...]]]] = {}
_REIGN_GOAL_NOTES: dict[str, tuple[int, dict[str, object]]] = {}
_REGION_BASELINES: dict[str, tuple[int, dict[str, str]]] = {}
_LEDGER_DECAY_TURN: dict[str, int] = {}


def _sim_id(world: "WorldState") -> str:
    return str(getattr(getattr(world, "simulation", None), "id", "") or "")


def _bucket(store: dict, sim_id: str, turn: int) -> dict:
    """取本局本回合的桶；回合一变就整桶丢掉（只留最新一回合）。"""
    entry = store.get(sim_id)
    if entry is None or entry[0] != turn:
        entry = (turn, {})
        store[sim_id] = entry
    return entry[1]


def era_transition_note(
    simulation_id: str, turn: int, country_id: str
) -> EraTransitionNote | None:
    """取该国本回合的时代跃迁记录；没跃就是 ``None``。只读，不消费。"""
    entry = _ERA_NOTES.get(str(simulation_id or ""))
    if entry is None or entry[0] != turn:
        return None
    return entry[1].get(country_id)


def ledger_change_notes(simulation_id: str, turn: int, country_id: str) -> tuple[LedgerChangeNote, ...]:
    entry = _LEDGER_NOTES.get(str(simulation_id or ""))
    if entry is None or entry[0] != int(turn):
        return ()
    return tuple(entry[1].get(str(country_id), ()))


def reign_goal_result_note(simulation_id: str, turn: int, country_id: str):
    """取最终回合已写入 WorldState 的同源目标结果；只读、不消费。"""
    entry = _REIGN_GOAL_NOTES.get(str(simulation_id or ""))
    if entry is None or entry[0] != int(turn):
        return None
    return entry[1].get(str(country_id))


def _remember_ledger_entry(world: "WorldState", turn: int, entry: LedgerEntry) -> None:
    note = LedgerChangeNote(
        turn=int(turn), pair_key=entry.pair_key, entry_id=entry.entry_id,
        kind=entry.kind, cause=entry.cause, from_country_id=entry.from_country_id,
        to_country_id=entry.to_country_id, summary=entry.summary,
    )
    bucket = _bucket(_LEDGER_NOTES, _sim_id(world), int(turn))
    for country_id in sorted({entry.from_country_id, entry.to_country_id}):
        bucket[country_id] = tuple(bucket.get(country_id, ())) + (note,)


def _append_warnings(bucket: dict, country_id: str, codes) -> None:
    if codes:
        bucket[country_id] = tuple(dict.fromkeys((*bucket.get(country_id, ()), *codes)))


def _stash_region_baseline(world: "WorldState", turn: int) -> None:
    regions = {
        str(rid): str(getattr(region, "controller_country_id", None)
                      or getattr(region, "owner_country_id", "") or "")
        for rid, region in sorted((getattr(world, "regions", None) or {}).items())
    }
    _REGION_BASELINES[_sim_id(world)] = (int(turn), regions)


def court_upkeep_warnings(
    simulation_id: str, turn: int, country_id: str | None = None
) -> tuple[str, ...]:
    """取本回合 UPKEEP ⑥ 的告警码（按国或全局）。诊断与测试用。"""
    entry = _UPKEEP_WARNINGS.get(str(simulation_id or ""))
    if entry is None or entry[0] != turn:
        return ()
    if country_id is not None:
        return entry[1].get(country_id, ())
    out: list[str] = []
    for cid in sorted(entry[1]):
        out.extend(entry[1][cid])
    return tuple(out)


LEGACY_AWARDED_EVENT_TYPE: str = "civ.legacy_awarded"

_LEGACY_NOTES: dict = {}


@dataclass(frozen=True)
class LegacyAwardNote:
    """一枚遗产落地的结构化记录（§7.1）。

    ``note`` 就是要进纪要的 ``source_event``，已经是人话；其余字段只有 ID，
    译名是呈现层的事（同 ``EraTransitionNote`` 的口径）。
    """

    country_id: str
    turn: int
    legacy_id: str
    note: str

    @property
    def event_type(self) -> str:
        return LEGACY_AWARDED_EVENT_TYPE

    @property
    def payload(self) -> dict[str, object]:
        return {
            "country_id": self.country_id,
            "turn": self.turn,
            "legacy_id": self.legacy_id,
            "source_event": self.note,
        }


def legacy_award_notes(
    simulation_id: str, turn: int, country_id: str
) -> tuple[LegacyAwardNote, ...]:
    """本局本回合该国新得的遗产。没有就是空元组。"""
    entry = _LEGACY_NOTES.get(simulation_id)
    if entry is None or entry[0] != turn:
        return ()
    return tuple(entry[1].get(country_id, ()))


def reset_court_upkeep_log() -> None:
    """清空两个缓冲。测试隔离用；生产路径不需要调它。"""
    _ERA_NOTES.clear()
    _UPKEEP_WARNINGS.clear()
    _LEGACY_NOTES.clear()
    _LEDGER_NOTES.clear()
    _REGION_BASELINES.clear()
    _LEDGER_DECAY_TURN.clear()


def initialize_court_civ_state(world: "WorldState", turn: int) -> None:
    """在采集本回合修正项前建立国家级科技与国策账。"""
    ensure_court_facility_gate()
    if not civ_enabled(world):
        return None
    t_rules = tech_rules(world)
    p_rules = policy_rules(world)
    for country_id in sorted(getattr(world, "countries", None) or {}):
        if t_rules is not None:
            ensure_tech_state(world, country_id, turn=turn, rules=t_rules)
        if p_rules is not None:
            ensure_policy_state(world, country_id, turn=turn, rules=p_rules)
    return None


def preview_court_upkeep_hook(world: "WorldState", turn: int) -> None:
    """在决策副本运行 UPKEEP ⑥，并隔离模块级诊断与防重复缓冲。"""
    stores = (
        _ERA_NOTES,
        _UPKEEP_WARNINGS,
        _LEGACY_NOTES,
        _LEDGER_NOTES,
        _REIGN_GOAL_NOTES,
        _REGION_BASELINES,
        _LEDGER_DECAY_TURN,
    )
    snapshots = [deepcopy(store) for store in stores]
    try:
        return run_court_upkeep_hook(world, turn)
    finally:
        for store, snapshot in zip(stores, snapshots):
            store.clear()
            store.update(snapshot)


def _research_points(
    world: "WorldState",
    country_id: str,
    turn: int,
    *,
    rules,
    state,
) -> float:
    """本回合该国的研究点。

    ``research_share`` 取自 ``world.civ_allocation``，而那是**上一回合**的君主拨付：
    一回合时滞是设计而非缺陷（冻结契约 §4.4）——今日批的钱今日就变成学问，
    内政大臣就永远不需要提前谋划。
    """
    industry = float(country_yield_summary(world, country_id).get("industry", 0.0) or 0.0)
    alloc = (getattr(world, "civ_allocation", None) or {}).get(country_id)
    # D-217：UPKEEP(T) 仅消费 DECISION(T-1) 的拨付。任何同回合、未来、
    # 更旧或缺失记录在读取比例/金额前即归零，因此绝不会误扣国库。
    if alloc is None or int(alloc.turn) != int(turn) - 1:
        return 0.0
    share = float(getattr(alloc, "research_share", 0.0) or 0.0)
    share = max(0.0, min(1.0, share))
    granted_gold = max(0.0, float(getattr(alloc, "research_gold", 0.0) or 0.0))
    gold_per_point = getattr(rules, "research_gold_per_point", None)
    if share <= 0.0 or granted_gold <= 0.0 or not gold_per_point:
        return 0.0

    # 无有效方向时不扣钱、不增新点；既有 research_points 仍由
    # advance_research 原样保留。两次 resolve 使用同一纯函数与同一状态。
    focus, _warnings = resolve_focus(rules, state)
    if not focus:
        return 0.0

    base = max(0.0, industry * share)
    resolved = resolve_for_world(
        world,
        turn,
        base,
        ModifierKind.RESEARCH_RATE,
        [(ModifierScope.WORLD, ""), (ModifierScope.COUNTRY, country_id)],
        turn_modifiers(world, turn),
        court_ruleset(world),
    )
    capacity_points = max(0.0, float(resolved.value))
    country = (getattr(world, "countries", None) or {}).get(country_id)
    if country is None:
        return 0.0
    payable_gold = min(granted_gold, max(0.0, float(country.treasury)))
    points = min(capacity_points, payable_gold / float(gold_per_point))
    if points <= 0.0:
        return 0.0

    # D-214：只扣本回合实际新增并投入的点数，整数国库单位向上取整。
    spent = int(math.ceil(points * float(gold_per_point)))
    country.treasury = max(0, country.treasury - spent)
    return points


def run_court_upkeep_hook(world: "WorldState", turn: int) -> None:
    """UPKEEP ⑥：科技推进、时代迁移、冷却递减、关系账目衰减。B2 填前两件。

    排在世界层四步（人口、税收、贸易、建设）**之后**：科技与时代的推进靠的是
    本回合已经结算完的产出，反过来会让科技吃到上一回合的陈数据。

    兼容模式（``ruleset_id == ""``）下除了登一下解锁门什么都不做，旧路径逐字节不变。
    """
    # §6.3：解锁门必须在 A 的建设判定看到它之前就已登记。幂等，每回合一次。
    ensure_court_facility_gate()
    if not civ_enabled(world):
        return None
    sim_id = _sim_id(world)
    warn_bucket = _bucket(_UPKEEP_WARNINGS, sim_id, turn)
    _stash_region_baseline(world, turn)
    l_rules = ledger_rules(world)
    if l_rules is not None:
        if WARN_LEDGER_RULESET_UNPRICED in l_rules.warnings:
            _append_warnings(warn_bucket, "", (WARN_LEDGER_RULESET_UNPRICED,))
        if _LEDGER_DECAY_TURN.get(sim_id) != int(turn):
            _append_warnings(warn_bucket, "", decay_relation_ledgers(world, turn, l_rules))
            _LEDGER_DECAY_TURN[sim_id] = int(turn)
    rules = tech_rules(world)
    if rules is None:
        return None
    if WARN_RESEARCH_GOLD_RATE_UNPRICED in rules.warnings:
        _append_warnings(warn_bucket, "", (WARN_RESEARCH_GOLD_RATE_UNPRICED,))
    notes = _bucket(_ERA_NOTES, sim_id, turn)
    legacy_bucket = _bucket(_LEGACY_NOTES, sim_id, turn)

    # 科技层未调参时（B5 之前的正常状态）「无可研项」是整包事实，不是各国各自的
    # 毛病；逐国报一遍只会刷日志（[自行决断 D-175]）。
    priced = has_priced_techs(rules)
    if not priced:
        _append_warnings(warn_bucket, "", (WARN_RULESET_UNPRICED,))
        log.info(
            "court upkeep tech warning: turn=%s code=%s", turn, WARN_RULESET_UNPRICED
        )

    p_rules = policy_rules(world)
    tech_first_finishers: list[tuple[str, str]] = []
    for country_id in sorted(getattr(world, "countries", None) or {}):
        state = ensure_tech_state(world, country_id, turn=turn, rules=rules)
        warnings: list[str] = []

        outcome = advance_research(
            rules,
            state,
            _research_points(
                world,
                country_id,
                turn,
                rules=rules,
                state=state,
            ),
        )
        warnings.extend(outcome.warnings)
        if outcome.completed:
            # ``advance_research`` 保证一回合至多一门，故这里恒取第一项。
            tech_first_finishers.append((country_id, outcome.completed[0]))

        era, era_warnings = era_transition_candidate(rules, state, world, turn)
        warnings.extend(era_warnings)
        if era is not None:
            previous = apply_era_transition(state, era, turn)
            note = EraTransitionNote(
                country_id=country_id,
                turn=int(turn),
                from_era=previous,
                to_era=era.id,
            )
            notes[country_id] = note
            log.info("%s %s", ERA_ADVANCED_EVENT_TYPE, note.payload)

        if not priced:
            warnings = [c for c in warnings if c != WARN_FOCUS_NO_CANDIDATE]
        # §7.1 和平类遗产：判定位置就是 UPKEEP ⑥。战事类（一次战争全胜）在
        # AFTERMATH ② 判，属 B4，本步不碰。遗产一次性、不可失，所以这里只增不减。
        if p_rules is not None:
            p_state = ensure_policy_state(world, country_id, turn=turn, rules=p_rules)
            enemies = getattr(world, "active_war_enemies", None)
            at_war = bool(enemies(country_id)) if callable(enemies) else False
            note_peace_progress(p_state, turn=turn, at_war=at_war)
            for spec in peace_legacies_due(p_rules, p_state, turn=turn, world=world):
                text = peace_legacy_note(spec)
                legacy_id = getattr(spec, "id", "") or ""
                if award_legacy(p_state, legacy_id, turn=turn, note=text) is None:
                    continue
                award = LegacyAwardNote(
                    country_id=country_id,
                    turn=int(turn),
                    legacy_id=legacy_id,
                    note=text,
                )
                legacy_bucket[country_id] = tuple(
                    legacy_bucket.get(country_id, ())
                ) + (award,)
                log.info("%s %s", LEGACY_AWARDED_EVENT_TYPE, award.payload)

        if warnings:
            # 一条退化一条告警：不报错、不静默（施工文档 B §6.2）。
            warn_bucket[country_id] = tuple(warnings)
            for code in warnings:
                log.warning(
                    "court upkeep tech warning: country=%s turn=%s code=%s",
                    country_id,
                    turn,
                    code,
                )

    # B5 补完 B3 留下的 ``tech_first``：规则没有指定某一门科技，所以语义是
    # 「本局最先研成任一门科技」。同回合并列时按国家 ID 字典序裁定，确保重放
    # 确定；遗产全局只颁一次，且仍走 ``award_legacy`` 的国家内幂等门。
    if p_rules is not None and tech_first_finishers:
        winner_id, tech_id = sorted(tech_first_finishers)[0]
        for spec in p_rules.legacies:
            if spec.condition_type != "tech_first":
                continue
            already_awarded = any(
                has_legacy(
                    ensure_policy_state(world, cid, turn=turn, rules=p_rules),
                    spec.id,
                )
                for cid in sorted(getattr(world, "countries", None) or {})
            )
            if already_awarded:
                continue
            winner = ensure_policy_state(
                world, winner_id, turn=turn, rules=p_rules
            )
            text = f"率先研成科技 {tech_id}"
            if award_legacy(winner, spec.id, turn=turn, note=text) is None:
                continue
            award = LegacyAwardNote(
                country_id=winner_id,
                turn=int(turn),
                legacy_id=spec.id,
                note=text,
            )
            legacy_bucket[winner_id] = tuple(
                legacy_bucket.get(winner_id, ())
            ) + (award,)
            log.info("%s %s", LEGACY_AWARDED_EVENT_TYPE, award.payload)

    return None


# ---------------------------------------------------------------- §7.4 国策改弦
# 改弦调用的温度与上限：输出只有一行 ``<POLICY_SHIFT>``，给多了没用。
POLICY_SHIFT_TEMPERATURE: float = 0.3
POLICY_SHIFT_MAX_TOKENS: int = 160
POLICY_SHIFTED_EVENT_TYPE: str = "civ.policy_shifted"


@dataclass(frozen=True)
class PolicyShiftInput:
    """三波留给改弦调用的两样东西：网关，以及本回合四席奔报的自由文本。

    [D-178] ``maybe_run_policy_shift(world, ctx)`` 的参数表由文档 A §12 冻结，
    里面没有网关；``turn_orchestrator.py`` 对双方冻结，不得为此加参数。于是
    三波跑完后由 ``court_decision_service`` 把这两样寄存到本模块，钩子再取走
    ——与时代跃迁记录同一套「按局按回合、只留最新一回合」的缓冲（D-173）。

    收窄说明：``ctx.effective_command.country_id`` 自带国家身份，寄存不必再管
    「这个 ctx 是哪国的」，只承担网关与奔报正文。
    """

    gateway: object | None
    texts_by_seat: dict[str, str]


@dataclass(frozen=True)
class PolicyShiftNote:
    """一次改弦的结构化记录。里面只有 ID，译名是呈现层的事。"""

    country_id: str
    turn: int
    axis_id: str
    from_option: str
    to_option: str
    reason: str

    @property
    def event_type(self) -> str:
        return POLICY_SHIFTED_EVENT_TYPE

    @property
    def payload(self) -> dict[str, object]:
        return {
            "country_id": self.country_id,
            "turn": self.turn,
            "axis_id": self.axis_id,
            "from_option": self.from_option,
            "to_option": self.to_option,
            "reason": self.reason,
        }


_SHIFT_INPUTS: dict[str, tuple[int, dict[str, PolicyShiftInput]]] = {}
_SHIFT_NOTES: dict[str, tuple[int, dict[str, PolicyShiftNote]]] = {}


def stash_policy_shift_inputs(
    *,
    world: "WorldState",
    turn: int,
    country_id: str,
    gateway: object | None,
    texts_by_seat: dict[str, str] | None = None,
) -> None:
    """三波跑完后寄存改弦调用的输入（D-178 的写入侧）。"""
    bucket = _bucket(_SHIFT_INPUTS, _sim_id(world), int(turn))
    bucket[str(country_id)] = PolicyShiftInput(
        gateway=gateway, texts_by_seat=dict(texts_by_seat or {})
    )


def _shift_input(
    world: "WorldState", turn: int, country_id: str
) -> PolicyShiftInput | None:
    entry = _SHIFT_INPUTS.get(_sim_id(world))
    if entry is None or entry[0] != int(turn):
        return None
    return entry[1].get(str(country_id))


def policy_shift_note(
    simulation_id: str, turn: int, country_id: str
) -> PolicyShiftNote | None:
    """取该国本回合的改弦记录；没改就是 ``None``。只读，不消费（纪要用）。"""
    entry = _SHIFT_NOTES.get(str(simulation_id or ""))
    if entry is None or entry[0] != turn:
        return None
    return entry[1].get(str(country_id))


def reset_policy_shift_log() -> None:
    """清空改弦寄存与记录。测试夹具用。"""
    _SHIFT_INPUTS.clear()
    _SHIFT_NOTES.clear()


def _shift_prompt(
    rules,
    state,
    axes: tuple,
    mentions: dict[str, tuple[str, ...]],
) -> tuple[str, str]:
    """§7.4 的极小输入：当前四轴 + 提过轴的席位与理由各一行 + 可选项清单。

    刻意不给地图、不给财政、不给往绩：这不是一次朝议，只是一次「要不要换」
    的问答。输入越小，模型越难把改弦写成一篇奔疏。
    """
    lines: list[str] = ["【当前国策】"]
    for axis in rules.axes:
        current = active_option(rules, state, axis.id)
        lines.append(f"- {axis.id}：{current.id if current is not None else axis.default_option}")
    lines.append("")
    lines.append("【本回合朝议提到的轴】")
    for seat in sorted(mentions):
        lines.append(f"- {seat}：{'、'.join(mentions[seat])}")
    lines.append("")
    lines.append("【今年可改的轴与可选项】")
    for axis in axes:
        lines.append(f"- {axis.id}：{'、'.join(axis.option_ids)}")
    lines.append("")
    lines.append(
        "如确有必要改弦，只回一行 "
        "<POLICY_SHIFT>轴ID|选项ID|一句理由</POLICY_SHIFT>；"
        f"理由不超过 {SHIFT_REASON_MAX_CHARS} 字。"
    )
    lines.append("若无必要，什么都不要回。不改弦是常态。")
    system = (
        "你是本国君主的国策参谋。国策是数十年尺度的取舍，"
        "不是每回合都要动的旋钮；绝大多数年份的正确答案是不动。"
    )
    return system, "\n".join(lines)


def maybe_run_policy_shift(world: "WorldState", ctx: "ExecutionContext") -> None:
    """DECISION 三波之后 ⑦：国策改弦（§7.4 极小调用）。函数名由文档 A §12 冻结。

    名字里的 ``maybe`` 是字面意思：绝大多数回合它什么都不做。§7.6 的目标是
    一局改 2–4 次，也就是五十回合里动四次；据此，「什么都没发生」才是本函数
    的正常返回。

    发起调用的前提是 §7.3 的**双条件**都过（冷却已满 + 本回合至少一位大臣
    在 MEMO 里提过这条轴）。一条都不满足时**不发起调用**——省下的不只是钱，
    更是避开「没人提过的改弦」这种无源的叙事。

    解析失败 / 超时 / 空输出 / 非法轴或非法选项，一律「不改弦」收场：不重试、
    不走 ``minister_repair``、不计入三波预算（§7.4）。异常在这里全部吞掉并记日志
    ——一个异常会顺着钩子往上冒，把一整回合掸翻。
    """
    if not civ_enabled(world):
        return None

    command = getattr(ctx, "effective_command", None)
    country_id = str(getattr(command, "country_id", "") or "")
    turn = int(getattr(command, "turn", 0) or 0)
    if not country_id or turn < 1:
        return None

    # D-213：复用三波之后现有 B 钩子，把已验证内政奏报中的研究方向写入
    # CountryTechState。此步必须早于下方任何国策早退；没有可改国策不等于
    # 没有研究方向。空串是 typed memo 中合法的 NONE，故会明确清空旧 focus。
    interior = (getattr(ctx, "validated_memos", None) or {}).get(
        CourtSeat.INTERIOR_MINISTER
    )
    t_rules = tech_rules(world)
    if isinstance(interior, InteriorMemo) and t_rules is not None:
        tech_state = ensure_tech_state(
            world, country_id, turn=turn, rules=t_rules
        )
        tech_state.current_focus = str(interior.research_focus_tech or "")

    rules = policy_rules(world)
    if rules is None or not rules.axes:
        return None

    stashed = _shift_input(world, turn, country_id)
    state = ensure_policy_state(world, country_id, turn=turn, rules=rules)
    mentions = axis_mentions(rules, stashed.texts_by_seat if stashed else {})
    mentioned = {axis_id for hits in mentions.values() for axis_id in hits}
    axes = shiftable_axes(
        rules, state, turn=turn, world=world, mentioned_axis_ids=mentioned
    )
    if not axes:
        # 冷却未过或无人提起：一个字的提示词都不要拼，直接回去。
        return None

    gateway = stashed.gateway if stashed is not None else None
    if gateway is None:
        log.info(
            "policy shift skipped, no gateway stashed: country=%s turn=%s",
            country_id,
            turn,
        )
        return None

    system, user = _shift_prompt(rules, state, axes, mentions)
    try:
        result = gateway.call(
            role=LLM_ROLE_MINISTER,
            system=system,
            user=user,
            country_id=country_id,
            temperature=POLICY_SHIFT_TEMPERATURE,
            max_tokens=POLICY_SHIFT_MAX_TOKENS,
        )
    except Exception as exc:  # noqa: BLE001 - §7.4：任何失败只是「不改弦」
        log.warning(
            "policy shift call failed: country=%s turn=%s err=%s",
            country_id,
            turn,
            exc,
        )
        return None

    shift = parse_policy_shift(
        str(getattr(result, "text", "") or ""),
        rules,
        allowed_axis_ids=[axis.id for axis in axes],
    )
    if shift is None:
        return None

    current = active_option(rules, state, shift.axis_id)
    from_option = current.id if current is not None else ""
    if from_option == shift.option_id:
        # 选了已在的选项等于没改：不记账，也不刷冷却。
        return None

    apply_policy_shift(state, shift.axis_id, shift.option_id, turn)
    _bucket(_SHIFT_NOTES, _sim_id(world), turn)[country_id] = PolicyShiftNote(
        country_id=country_id,
        turn=turn,
        axis_id=shift.axis_id,
        from_option=from_option,
        to_option=shift.option_id,
        reason=shift.reason[:SHIFT_REASON_MAX_CHARS],
    )
    log.info(
        "policy shifted: country=%s turn=%s axis=%s %s -> %s",
        country_id,
        turn,
        shift.axis_id,
        from_option,
        shift.option_id,
    )
    return None


def _entry_once(
    world: "WorldState", *, kind: LedgerKind, from_country_id: str, to_country_id: str,
    turn: int, weight: float | None, cause: str, marker: str, summary: str,
) -> LedgerEntry | None:
    if weight is None or not from_country_id or not to_country_id:
        return None
    for ledger in (getattr(world, "relation_ledger", None) or {}).values():
        if any(e.kind is kind and e.from_country_id == from_country_id
               and e.to_country_id == to_country_id and e.note == marker
               for e in ledger.entries):
            return None
    entry = append_ledger_entry(
        world, kind=kind, from_country_id=from_country_id, to_country_id=to_country_id,
        opened_turn=int(turn), weight=float(weight), cause=cause, summary=summary, note=marker,
    )
    _remember_ledger_entry(world, int(turn), entry)
    return entry


def _record_world_relation_changes(world: "WorldState", turn: int, rules) -> None:
    for war_id, war in sorted((getattr(world, "wars", None) or {}).items()):
        if int(getattr(war, "start_turn", -1)) != int(turn):
            continue
        for harmed in sorted(war.defenders):
            for aggressor in sorted(war.attackers):
                _entry_once(
                    world, kind=LedgerKind.GRUDGE, from_country_id=harmed,
                    to_country_id=aggressor, turn=turn,
                    weight=rules.cause_weight("BETRAYAL"), cause="BETRAYAL",
                    marker=f"war:{war_id}:declared:{aggressor}:{harmed}",
                    summary=f"{harmed} 记 {aggressor} 侵攻之怨",
                )
    for proposal_id, proposal in sorted((getattr(world, "proposals", None) or {}).items()):
        ptype = str(getattr(getattr(proposal, "type", ""), "value", getattr(proposal, "type", "")))
        status = str(getattr(getattr(proposal, "status", ""), "value", getattr(proposal, "status", "")))
        if ptype != "CALL_TO_ARMS" or status != "ACCEPTED":
            continue
        for rescuer in sorted(getattr(proposal, "recipients", ()) or ()):
            _entry_once(
                world, kind=LedgerKind.GRATITUDE, from_country_id=str(proposal.sender),
                to_country_id=str(rescuer), turn=turn,
                weight=rules.cause_weight("RESCUE"), cause="RESCUE",
                marker=f"proposal:{proposal_id}:rescue:{proposal.sender}:{rescuer}",
                summary=f"{proposal.sender} 记 {rescuer} 援战之恩",
            )
    baseline_entry = _REGION_BASELINES.get(_sim_id(world))
    if baseline_entry is None or baseline_entry[0] != int(turn):
        return
    baseline = baseline_entry[1]
    for region_id, region in sorted((getattr(world, "regions", None) or {}).items()):
        old = baseline.get(str(region_id), "")
        new = str(getattr(region, "controller_country_id", None)
                  or getattr(region, "owner_country_id", "") or "")
        if old and new and old != new:
            _entry_once(
                world, kind=LedgerKind.GRUDGE, from_country_id=old, to_country_id=new,
                turn=turn, weight=rules.cause_weight("CONQUEST"), cause="CONQUEST",
                marker=f"region:{region_id}:control:{old}:{new}:{turn}",
                summary=f"{old} 记 {new} 夺取 {region_id} 之怨",
            )


def _award_war_legacies(world: "WorldState", turn: int) -> None:
    rules = policy_rules(world)
    if rules is None:
        return
    specs = tuple(s for s in getattr(rules, "legacies", ()) or ()
                  if getattr(s, "condition_type", "") == "war_won_outright")
    bucket = _bucket(_LEGACY_NOTES, _sim_id(world), int(turn))
    for war_id, war in sorted((getattr(world, "wars", None) or {}).items()):
        if int(getattr(war, "end_turn", -1) or -1) != int(turn):
            continue
        scores = getattr(war, "war_score_by_country", None) or {}
        attackers, defenders = tuple(sorted(war.attackers)), tuple(sorted(war.defenders))
        attack_score = sum(float(scores.get(cid, 0.0) or 0.0) for cid in attackers)
        defend_score = sum(float(scores.get(cid, 0.0) or 0.0) for cid in defenders)
        winners = attackers if attack_score > 0 > defend_score else (
            defenders if defend_score > 0 > attack_score else ()
        )
        for country_id in winners:
            state = ensure_policy_state(world, country_id, turn=turn, rules=rules)
            for spec in specs:
                text = f"在战争 {war_id} 中取得全胜"
                if award_legacy(state, spec.id, turn=turn, note=text) is None:
                    continue
                note = LegacyAwardNote(country_id=country_id, turn=int(turn),
                                       legacy_id=spec.id, note=text)
                bucket[country_id] = tuple(bucket.get(country_id, ())) + (note,)


def run_court_aftermath_hook(world: "WorldState", turn: int) -> None:
    """AFTERMATH ②：战后恩怨、承诺结清与战事遗产。"""
    if not civ_enabled(world):
        return None
    rules = ledger_rules(world)
    if rules is not None:
        _record_world_relation_changes(world, int(turn), rules)
        mark_fulfilled_promises(world, int(turn))
        outcomes = settle_due_promises(world, int(turn), rules)
        for outcome in outcomes:
            if not outcome.derived_entry_id:
                continue
            for ledger in (getattr(world, "relation_ledger", None) or {}).values():
                entry = next((e for e in ledger.entries
                              if e.entry_id == outcome.derived_entry_id), None)
                if entry is not None:
                    _remember_ledger_entry(world, int(turn), entry)
                    break
    _award_war_legacies(world, int(turn))
    goal_results = evaluate_reign_goals(world, int(turn))
    goal_bucket = _bucket(_REIGN_GOAL_NOTES, _sim_id(world), int(turn))
    for result in goal_results:
        goal_bucket[result.country_id] = result
    return None


__all__ = [
    "POLICY_SHIFTED_EVENT_TYPE",
    "POLICY_SHIFT_MAX_TOKENS",
    "POLICY_SHIFT_TEMPERATURE",
    "PolicyShiftInput",
    "PolicyShiftNote",
    "policy_shift_note",
    "reset_policy_shift_log",
    "stash_policy_shift_inputs",
    "ERA_ADVANCED_EVENT_TYPE",
    "EraTransitionNote",
    "court_upkeep_warnings",
    "LedgerChangeNote",
    "ledger_change_notes",
    "reign_goal_result_note",
    "era_transition_note",
    "maybe_run_policy_shift",
    "LEGACY_AWARDED_EVENT_TYPE",
    "LegacyAwardNote",
    "legacy_award_notes",
    "reset_court_upkeep_log",
    "run_court_aftermath_hook",
    "run_court_upkeep_hook",
]
