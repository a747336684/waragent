"""Commit B2 · 科技与时代（机制 11）的行为契约。

为何不拿产品规则包 ``classical`` 测：那份里的数值全是 ``~``（调参在 A6/B5），
没有价钱就无法验「投点能不能成」。本文件因此用
``backend/tests/fixtures/rulesets/b2_tech_fixture``（数值已填，仅供测试），
并额外留一条测试盯住 classical 仍然未定价——防的是「为了让测试跑起来而提前往
产品规则包里填数」这类改法。
“一回合只成一门/只跃一级”与“缺值只降级不抛错”是这一步的两根主梁。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from app.agents.court_state_compiler import CivTechFacts, TechProgressFact
from app.agents.seat_prompt_renderer import (
    CIV_TECH_ENTRIES_LISTED_MAX,
    _era_line,
    _monarch_civ_line,
    _tech_progress_lines,
)
from app.domain import visibility as visibility_module
from app.domain.court import CourtSeat, SeatOutcome
from app.domain.court_memos import AdvisoryLimits, LimitSource
from app.domain.modifiers import (
    ModifierKind,
    ModifierScope,
    ModifierSource,
    resolve,
)
from app.domain.ruleset import default_rulesets_root, load_ruleset
from app.domain.tech import (
    CATCHUP_SOURCE_ID,
    WARN_DEFAULT_FOCUS_UNAVAILABLE,
    WARN_ERA_MIN_YEARS_UNSET,
    WARN_FOCUS_ALREADY_DONE,
    WARN_FOCUS_COST_UNSET,
    WARN_FOCUS_NO_CANDIDATE,
    WARN_FOCUS_PREREQ_UNMET,
    WARN_FOCUS_UNKNOWN,
    CountryTechState,
    advance_research,
    apply_era_transition,
    catchup_modifier_spec,
    era_transition_candidate,
    eras_behind,
    has_priced_techs,
    parse_tech_rules,
    resolve_focus,
)
from app.domain.visibility import visible_to
from app.domain.visibility_court import (
    COURT_VISIBILITY,
    register_court_layer_visibility,
)
from app.engine.court_minutes import build_court_minute

FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "rulesets"
FIXTURE_ID = "b2_tech_fixture"
CID = "asteria"
SIM = "sim_civ_tech"


@pytest.fixture()
def ruleset():
    return load_ruleset(FIXTURE_ROOT / FIXTURE_ID)


@pytest.fixture()
def rules(ruleset):
    parsed = parse_tech_rules(ruleset.tech)
    # 夹具本身必须是干净的：夹具自己冒告警，后面每一条断言都不可信。
    assert parsed.warnings == ()
    return parsed


@dataclass
class _StubWorld:
    """只带本步用得到的三个属性的世界替身。

    用替身而不是真 ``WorldState``，是为了把「时代门槛算得对不对」跟地图、人口、
    场景加载完全隔开：``turns_for()`` 只看 ``turn_span_years``，时代领先面只看
    ``country_tech``。字段名与真 ``WorldState`` 一致，换回真世界不需改测试。
    """

    ruleset_id: str = FIXTURE_ID
    turn_span_years: float = 2.0
    country_tech: dict = field(default_factory=dict)


# ============================================================ B5 产品包已定价
def test_classical_pack_is_priced_at_b5_closeout() -> None:
    """B5 必须交付四时代、十二科技及完整价钱。"""
    classical = load_ruleset(default_rulesets_root() / "classical")
    parsed = parse_tech_rules(classical.tech)
    assert has_priced_techs(parsed) is True
    assert len(parsed.eras) == 4
    assert len(parsed.techs) == 12
    assert all(spec.cost is not None and spec.cost > 0 for spec in parsed.techs)


def test_fixture_pack_is_priced_and_two_years_per_turn(ruleset, rules) -> None:
    assert has_priced_techs(rules) is True
    assert ruleset.turn_span_years == 2.0
    # 年 -> 回合：ceil(5 / 2) = 3。写死 5 的实现会在这里被拓住。
    assert ruleset.turns_for(5.0) == 3


# ============================================================ 投点与溢出结转
def test_research_finishes_one_tech_per_turn_and_parks_the_overflow(rules) -> None:
    """D-171：一回合至多成一门，溢出留池下回合接着投。

    30 点足够同时付清 t_b1(4) 与 t_a1(10)，但本回合只能成 t_b1——否则长局里
    一回合连成五门，科技树会在一个回合内被推平。
    """
    state = CountryTechState(era="e1", current_focus="t_b1")

    first = advance_research(rules, state, 30.0)
    assert first.completed == ("t_b1",)
    assert "t_a1" not in state.unlocked
    assert state.research_points == pytest.approx(26.0)
    assert state.current_focus == ""  # 成了就清方向，下回合重新裁定

    # 第二回合不给新点数：光靠留池的 26 点就能成默认方向 t_a1(10)。
    second = advance_research(rules, state, 0.0)
    assert second.focus == "t_a1"
    assert second.completed == ("t_a1",)
    assert state.research_points == pytest.approx(16.0)
    assert sorted(state.unlocked) == ["t_a1", "t_b1"]


def test_partial_progress_accumulates_instead_of_resetting(rules) -> None:
    state = CountryTechState(era="e1", current_focus="t_a1")
    advance_research(rules, state, 6.0)
    assert state.progress["t_a1"] == pytest.approx(6.0)
    assert state.unlocked == []

    outcome = advance_research(rules, state, 6.0)
    assert outcome.completed == ("t_a1",)
    # 6 + 6 - 10 = 2 点回池，且已成科技不再占着 progress。
    assert state.research_points == pytest.approx(2.0)
    assert "t_a1" not in state.progress


def test_points_are_never_lost_when_nothing_is_researchable(rules) -> None:
    """无可研时点数留池 + 一条告警，而不是默默蒸发。"""
    state = CountryTechState(
        era="e1", unlocked=["t_a1", "t_a2", "t_b1", "t_x1"], research_points=3.0
    )
    outcome = advance_research(rules, state, 5.0)
    assert outcome.focus == ""
    assert outcome.completed == ()
    assert WARN_FOCUS_NO_CANDIDATE in outcome.warnings
    assert state.research_points == pytest.approx(8.0)


# ============================================================ RESEARCH_FOCUS 降级
@pytest.mark.parametrize(
    "requested, expected_warning",
    [
        ("没有这门学", WARN_FOCUS_UNKNOWN),
        ("t_a2", WARN_FOCUS_PREREQ_UNMET),  # 前置 t_a1 未成
        ("t_x1", WARN_FOCUS_COST_UNSET),  # 规则包未填价（D-170）
    ],
)
def test_focus_degradations_warn_once_and_fall_back(
    rules, requested: str, expected_warning: str
) -> None:
    """三种降级各出一条告警，且都落回默认优先项，绝不抛异常（D-170）。

    内政奏报里的 ``RESEARCH_FOCUS`` 是 LLM 填的自由文本，它**一定**会出现错误 ID。
    抛异常等于让一句废话终止整个回合。
    """
    state = CountryTechState(era="e1", current_focus=requested)
    focus, warnings = resolve_focus(rules, state)
    assert warnings == (expected_warning,)
    assert focus == "t_a1"  # 规则包声明的 default_focus


def test_already_completed_focus_falls_through_to_the_next_candidate(rules) -> None:
    """第四种降级：指的那门已经研完，而默认项恰好也是它。

    此时两条告警都要出（所请已成 + 默认项不可用），并按字典序取可研首项：
    确定性优先于“聪明”，否则重放会跑出两段历史。
    """
    state = CountryTechState(era="e1", current_focus="t_a1", unlocked=["t_a1"])
    focus, warnings = resolve_focus(rules, state)
    assert warnings[0] == WARN_FOCUS_ALREADY_DONE
    assert WARN_DEFAULT_FOCUS_UNAVAILABLE in warnings
    assert focus == "t_b1"


def test_empty_focus_is_legal_and_silent(rules) -> None:
    """NONE（空串）是合法奏报，不算降级，不得报告警。"""
    state = CountryTechState(era="e1", current_focus="")
    focus, warnings = resolve_focus(rules, state)
    assert (focus, warnings) == ("t_a1", ())


# ============================================================ 时代门槛
def test_era_gate_converts_years_into_turns(rules) -> None:
    """``min_years: 5`` 在 2 年/回合的局里 = 3 回合，不是 5 回合。"""
    world = _StubWorld()
    state = CountryTechState(era="e1", era_entered_turn=1, unlocked=["t_a1", "t_b1"])

    assert era_transition_candidate(rules, state, world, 3) == (None, ())
    candidate, warnings = era_transition_candidate(rules, state, world, 4)
    assert warnings == ()
    assert candidate is not None and candidate.id == "e2"


def test_era_transition_takes_one_step_per_turn(rules) -> None:
    """即使 e3 的条件也已满足，一回合也只能从 e1 跃到 e2。"""
    world = _StubWorld()
    state = CountryTechState(
        era="e1", era_entered_turn=1, unlocked=["t_a1", "t_a2", "t_b1"]
    )

    candidate, _ = era_transition_candidate(rules, state, world, 10)
    assert candidate is not None and candidate.id == "e2"

    previous = apply_era_transition(state, candidate, 10)
    assert (previous, state.era, state.era_entered_turn) == ("e1", "e2", 10)

    # 同一回合再问：不得再跃。e3 未填 ``min_years`` -> 不可用 + 一条告警。
    again, warnings = era_transition_candidate(rules, state, world, 10)
    assert again is None
    assert warnings == (WARN_ERA_MIN_YEARS_UNSET,)


# ============================================================ 修正栈接线
def test_era_and_tech_modifiers_land_in_resolved_value_applied(
    rules, ruleset, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§12 DoD：ERA / TECH 修正项必须真的出现在 ``ResolvedValue.applied`` 里。

    只看“提供器返回了几条”不够：修正可能因 scope 对不上而在 ``resolve()``
    里静静落选。所以这里一直算到最终值。
    """
    from app.engine import modifier_providers_court as providers

    monkeypatch.setattr(providers, "tech_rules", lambda world: rules)
    world = _StubWorld(
        country_tech={
            "lead": CountryTechState(era="e3", unlocked=["t_a1"]),
            "laggard": CountryTechState(era="e1", unlocked=["t_a1", "t_b1"]),
        }
    )

    era_mods = providers.era_provider(world)
    tech_mods = providers.tech_provider(world)
    assert era_mods and all(m.source is ModifierSource.ERA for m in era_mods)
    assert tech_mods and all(m.source is ModifierSource.TECH for m in tech_mods)

    laggard_chain = [(ModifierScope.WORLD, ""), (ModifierScope.COUNTRY, "laggard")]

    industry = resolve(
        1.0, ModifierKind.INDUSTRY_YIELD, laggard_chain, list(era_mods), ruleset=ruleset
    )
    assert ModifierSource.ERA in {m.source for m in industry.applied}
    assert industry.value == pytest.approx(3.0)  # 1 + e1 的 add 2

    research = resolve(
        1.0, ModifierKind.RESEARCH_RATE, laggard_chain, list(tech_mods), ruleset=ruleset
    )
    assert ModifierSource.TECH in {m.source for m in research.applied}

    # 落后国拿得到追赶修正，领先国拿不到；因此前者的研发速率严格更高。
    lead_chain = [(ModifierScope.WORLD, ""), (ModifierScope.COUNTRY, "lead")]
    lead_research = resolve(
        1.0, ModifierKind.RESEARCH_RATE, lead_chain, list(tech_mods), ruleset=ruleset
    )
    assert research.value > lead_research.value
    assert any(m.source_id == CATCHUP_SOURCE_ID for m in tech_mods)


def test_catchup_is_linear_in_eras_behind_and_absent_for_the_leader(rules) -> None:
    world = _StubWorld(
        country_tech={
            "lead": CountryTechState(era="e3"),
            "laggard": CountryTechState(era="e1"),
        }
    )
    behind = eras_behind(rules, world.country_tech["laggard"], world)
    assert behind == 2

    spec, warnings = catchup_modifier_spec(rules, behind)
    assert warnings == ()
    assert spec is not None
    assert spec.kind is ModifierKind.RESEARCH_RATE
    assert spec.add == pytest.approx(4.0)  # 2.0 × 2 级
    assert spec.mul == pytest.approx(1.5)  # 1 + 0.25 × 2 级

    # 领先者不需要补贴，也不值得报告警。
    assert eras_behind(rules, world.country_tech["lead"], world) == 0
    assert catchup_modifier_spec(rules, 0) == (None, ())


# ============================================================ 可见性哨兵
def test_sentinel_field_is_invisible_to_every_seat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§9.4 要求哨兵字段元测试，D-153 禁止往**全局**表里塞哨兵。

    两者共存的办法：把登记表换成本测试自己的一份（monkeypatch），哨兵只活在这一份里。
    否则一个叫 ``__sentinel__`` 的字段会跟着产品一起上线。
    """
    monkeypatch.setattr(visibility_module, "_REGISTRY", {})
    register_court_layer_visibility()

    assert visible_to("country_tech.era", CourtSeat.FINANCE_MINISTER) is True
    # 未登记的字段对每一席都不可见（默认拒绝，而不是默认放行）。
    for seat in CourtSeat:
        assert visible_to("country_tech.__sentinel__", seat) is False

    # D-153 本体：哨兵永远不得出现在产品表里。
    assert not any(path.endswith("__sentinel__") for path in COURT_VISIBILITY)


# ============================================================ 纪要第一段
class _Result:
    """鸭子类型的席位结果存根（``build_court_minute`` 只读这几个属性）。"""

    def __init__(self, seat: CourtSeat, outcome: SeatOutcome, reason: str = "") -> None:
        self.seat = seat
        self.memo = None
        self.outcome = outcome
        self.reason = reason


def _seat_results() -> dict:
    results = {
        seat: _Result(seat, SeatOutcome.SICK, "本用例不关心奏报")
        for seat in (
            CourtSeat.WAR_MINISTER,
            CourtSeat.FINANCE_MINISTER,
            CourtSeat.FOREIGN_MINISTER,
            CourtSeat.INTERIOR_MINISTER,
        )
    }
    results[CourtSeat.MONARCH] = _Result(CourtSeat.MONARCH, SeatOutcome.COMPLETED)
    return results


def _unknown_limits() -> AdvisoryLimits:
    return AdvisoryLimits(
        finance_gold=None,
        finance_manpower=None,
        finance_food=None,
        finance_source=LimitSource.UNKNOWN,
        interior_manpower=None,
        interior_source=LimitSource.UNKNOWN,
        stability_cost=None,
        stability_cost_source=LimitSource.UNKNOWN,
    )


def _minute(**kwargs):
    return build_court_minute(
        simulation_id=SIM,
        country_id=CID,
        turn=3,
        session_id="cs_civ_tech",
        seat_results=_seat_results(),
        limits=_unknown_limits(),
        ruling=None,
        official_command_id="cmd_1",
        **kwargs,
    )


def test_minute_records_the_era_transition(monkeypatch: pytest.MonkeyPatch) -> None:
    """§12 DoD：时代跃迁进纪要第 1 段。

    跃迁不是第五份奏报（``_one_summary_per_minister`` 只容四席），而是纪要自己的一行。
    """
    from app.engine import civ_court_hooks as hooks

    note = hooks.EraTransitionNote(country_id=CID, turn=3, from_era="e1", to_era="e2")
    monkeypatch.setattr(hooks, "era_transition_note", lambda sim, turn, cid: note)

    minute = _minute()
    assert "e1" in minute.era_transition_line
    assert "e2" in minute.era_transition_line
    # 四席奏报摘要不得因为多了这一行而变成五份。
    assert len(minute.memo_summaries) == 4


def test_minute_line_is_empty_without_a_transition() -> None:
    """没跃迁就是空串：旧局与未开文明层的局逐字节不变。"""
    assert _minute().era_transition_line == ""


def test_explicit_empty_line_overrides_the_buffer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.engine import civ_court_hooks as hooks

    note = hooks.EraTransitionNote(country_id=CID, turn=3, from_era="e1", to_era="e2")
    monkeypatch.setattr(hooks, "era_transition_note", lambda sim, turn, cid: note)
    assert _minute(era_transition_line="").era_transition_line == ""


# ============================================================ 渲染层
def test_renderer_emits_nothing_without_civ_facts() -> None:
    """``civ_tech is None`` 时三个新块全部产出空列表。

    这是「未开文明层时提示词逐字节不变」的地基：只要这三个函数返空，
    ``lines.extend(...)`` 就不可能改变任何一行。
    """
    assert _era_line(None) == []
    assert _tech_progress_lines(None) == []
    assert _monarch_civ_line(None) == []


def test_renderer_truncates_entries_and_refuses_to_fake_a_percentage() -> None:
    facts = CivTechFacts(
        era_id="e1",
        era_name="e1",
        focus_tech_id="t_a1",
        focus_tech_name="t_a1",
        completed_count=1,
        entries=tuple(
            TechProgressFact(
                tech_id=f"t_{i}",
                tech_name=f"t_{i}",
                progress_points=float(i),
                cost_points=None,  # 未定价：不得编百分比（D-170）
            )
            for i in range(5)
        ),
    )
    lines = _tech_progress_lines(facts)
    entry_lines = [line for line in lines if line.startswith("· ")]
    assert len(entry_lines) == CIV_TECH_ENTRIES_LISTED_MAX == 3

    body = "\n".join(lines)
    assert "本包未载所需点数" in body
    assert "%" not in body
    assert "共 5 项" in body  # 截断时报真实总数（与 D-167 同口径）


def test_renderer_flags_the_last_era_available_in_the_pack() -> None:
    lines = _era_line(CivTechFacts(era_id="e3", era_name="e3", era_is_max=True))
    assert len(lines) == 1
    assert "【时代】" in lines[0]
    assert "最末一代" in lines[0]
