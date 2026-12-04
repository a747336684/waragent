"""按席位编译事实的测试（施工文档 §6.1 / §6.2 / §16.1）。

核心断言是**信息边界**：五个白名单类型的字段集逐字锁死，
一旦有人给财政加上战线部署，这里先红。
"""
from __future__ import annotations

import dataclasses as dc
import os

from app.agents.court_state_compiler import (
    FIXED_FACTION_NAMES,
    CourtViewPackage,
    FinanceVisibleFacts,
    ForeignVisibleFacts,
    InteriorVisibleFacts,
    MonarchVisibleFacts,
    StateFacts,
    WarVisibleFacts,
    compile_court_view,
    compile_state_facts,
    memo_context_for,
    prune_seat_memories,
)
from app.domain.court import CourtSeat, SeatMemoryEntry
from app.domain.court_memos import AdvisoryLimits, LimitSource
from app.domain.enums import SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios",
    "default_world.yaml",
)


def _bootstrap_world() -> WorldState:
    lr = load_scenario(SCENARIO_PATH)
    sim = Simulation(
        id="sim-court",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=0,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _facts() -> tuple[WorldState, StateFacts]:
    world = _bootstrap_world()
    country_id = sorted(world.countries.keys())[0]
    return world, compile_state_facts(country_id=country_id, world=world)


def _limits() -> AdvisoryLimits:
    return AdvisoryLimits(
        finance_gold=1000,
        finance_manpower=2000,
        finance_food=1500,
        finance_source=LimitSource.MEMO,
        interior_manpower=1800,
        interior_source=LimitSource.MEMO,
        stability_cost=0.10,
        stability_cost_source=LimitSource.MEMO,
    )


# ---------------------------------------------------------------- 事实层
def test_state_facts_basic_shape():
    world, facts = _facts()
    c = world.countries[facts.country_id]
    assert facts.simulation_id == "sim-court"
    assert facts.turn == 0
    assert facts.max_turns == world.simulation.max_turns
    assert facts.country_name == c.name
    assert facts.ledger.treasury == int(c.treasury)
    assert facts.manpower.available == int(c.manpower_available)


def test_unknown_country_raises():
    world = _bootstrap_world()
    raised = False
    try:
        compile_state_facts(country_id="C_NOPE", world=world)
    except ValueError:
        raised = True
    assert raised


def test_commitment_ranges_match_leader_chain():
    _, facts = _facts()
    assert facts.commitment_ranges["PROBE"] == (0.10, 0.25)
    assert facts.commitment_ranges["ASSAULT"] == (0.20, 0.60)
    assert facts.commitment_ranges["BREAKTHROUGH"] == (0.50, 0.80)
    assert "MOBILIZE" in facts.commitment_ranges


def test_no_wars_at_turn_zero():
    _, facts = _facts()
    assert facts.wars == ()


def test_relations_exclude_self():
    _, facts = _facts()
    assert facts.relations
    assert all(r.country_id != facts.country_id for r in facts.relations)


def test_turn_override_is_honoured():
    world = _bootstrap_world()
    cid = sorted(world.countries.keys())[0]
    assert compile_state_facts(country_id=cid, world=world, turn=7).turn == 7


# ---------------------------------------------------------------- 白名单字段集
def _names(t) -> list[str]:
    return [f.name for f in dc.fields(t)]


def test_finance_whitelist_is_exact():
    assert _names(FinanceVisibleFacts) == [
        "country_name",
        "turn",
        "max_turns",
        "ledger",
        "manpower",
        "stability_band",
        "war_exhaustion_band",
        "government_status_text",
        "active_war_count",
        "pending_proposal_count",
        "flags",
        "trade_routes",
        # Commit B2：时代与科技事实（机制 11）。已按 §4.5 登记表切分：
        # 同一个字段名在不同席位里装的内容不同，而不是各席拿到同一份再自己遮。
        "civ_tech",
        "score_facts",
        "projected_food_need",
    ]


def test_interior_whitelist_is_exact():
    assert _names(InteriorVisibleFacts) == [
        "country_name",
        "turn",
        "max_turns",
        "manpower",
        "home",
        "food_stock",
        "faction_names",
        "active_war_count",
        "faction_mood_facts_available",
        # Commit B1：文明层四项事实（冻结契约 §4.3 / §5.1）。白名单是类型问题，
        # 所以新增字段必须在这里显式过一遍，避免下一次悄悄多塞一个跨席位事实。
        "civ_enabled",
        "buildable_cell_keys",
        "buildable_facilities",
        "works_queue",
        "max_proposed_works_per_turn",
        "researchable_tech_ids",
        "researchable_techs",
        "research_gold_per_point",
        # Commit B2：时代与科技事实（机制 11）。已按 §4.5 登记表切分：
        # 同一个字段名在不同席位里装的内容不同，而不是各席拿到同一份再自己遮。
        "civ_tech",
        "has_unfulfilled_promise",
        "score_facts",
        "projected_food_need",
    ]


def test_war_whitelist_is_exact():
    assert _names(WarVisibleFacts) == [
        "country_name",
        "turn",
        "max_turns",
        "military",
        "manpower",
        "wars",
        "commitment_ranges",
        "advisory_limits",
        # Commit B2：时代与科技事实（机制 11）。已按 §4.5 登记表切分：
        # 同一个字段名在不同席位里装的内容不同，而不是各席拿到同一份再自己遮。
        "civ_tech",
        "has_old_grudge",
        "score_facts",
    ]


def test_foreign_whitelist_is_exact():
    assert _names(ForeignVisibleFacts) == [
        "country_name",
        "turn",
        "max_turns",
        "relations",
        "pending_proposals",
        "diplomatic_targets",
        "war_digests",
        "own_reputation_band",
        "advisory_limits",
        "trade_routes",
        # Commit B2：时代与科技事实（机制 11）。已按 §4.5 登记表切分：
        # 同一个字段名在不同席位里装的内容不同，而不是各席拿到同一份再自己遮。
        "civ_tech",
        "ledger_entries",
        "ledger_remaining_count",
        "score_facts",
    ]


def test_monarch_whitelist_is_exact():
    assert _names(MonarchVisibleFacts) == [
        "facts",
        "advisory_limits",
        # Commit B2：君主拿到的是五席里最全的一份，但仍经同一张登记表。
        "civ_tech",
        "civ_grant_rules",
        "ledger_summaries",
        "score_facts",
        "projected_food_need",
    ]


def test_finance_cannot_see_fronts_or_ledgerless_seats_cannot_see_gold():
    """跨席位泄露在类型层就不可能（D-24）。"""
    finance = set(_names(FinanceVisibleFacts))
    war = set(_names(WarVisibleFacts))
    foreign = set(_names(ForeignVisibleFacts))
    interior = set(_names(InteriorVisibleFacts))
    assert "wars" not in finance
    assert "military" not in finance
    assert "ledger" not in war
    assert "ledger" not in foreign
    assert "ledger" not in interior
    assert "wars" not in foreign  # 外务只有 war_digests
    assert "relations" not in war


# ---------------------------------------------------------------- 视图包
def test_finance_view_has_no_legal_actions():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.FINANCE_MINISTER, facts=facts, world=world
    )
    assert isinstance(view, CourtViewPackage)
    assert view.legal_actions is None
    assert isinstance(view.visible_facts, FinanceVisibleFacts)
    assert view.output_contract_version == 1
    assert view.trust_band == ""
    assert view.private_memories == ()


def test_interior_view_lists_fixed_factions():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.INTERIOR_MINISTER, facts=facts, world=world
    )
    assert view.legal_actions is None
    assert isinstance(view.visible_facts, InteriorVisibleFacts)
    assert view.visible_facts.faction_names == FIXED_FACTION_NAMES


def test_second_wave_seats_require_advisory_limits():
    world, facts = _facts()
    for seat in (
        CourtSeat.WAR_MINISTER,
        CourtSeat.FOREIGN_MINISTER,
        CourtSeat.MONARCH,
    ):
        raised = False
        try:
            compile_court_view(seat=seat, facts=facts, world=world)
        except ValueError:
            raised = True
        assert raised, seat.value


def test_war_view_gets_military_only_actions():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.WAR_MINISTER,
        facts=facts,
        world=world,
        advisory_limits=_limits(),
    )
    assert view.legal_actions is not None
    assert view.legal_actions.diplomatic == []
    assert view.legal_actions.main_military
    # 原事实不得被就地改写
    assert facts.legal_actions.diplomatic


def test_foreign_view_gets_diplomatic_only_actions():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.FOREIGN_MINISTER,
        facts=facts,
        world=world,
        advisory_limits=_limits(),
    )
    assert view.legal_actions is not None
    assert view.legal_actions.main_military == []
    assert view.legal_actions.attack_target_owners == []
    assert view.legal_actions.diplomatic
    assert facts.legal_actions.main_military


def test_monarch_view_sees_everything():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.MONARCH,
        facts=facts,
        world=world,
        advisory_limits=_limits(),
    )
    assert isinstance(view.visible_facts, MonarchVisibleFacts)
    assert view.visible_facts.facts is facts
    assert view.legal_actions is facts.legal_actions


# ---------------------------------------------------------------- 适配器
def test_memo_context_for_finance_carries_real_stock():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.FINANCE_MINISTER, facts=facts, world=world
    )
    ctx = memo_context_for(view)
    assert ctx.seat is CourtSeat.FINANCE_MINISTER
    assert ctx.stock_gold == facts.ledger.treasury
    assert ctx.stock_manpower == facts.manpower.available
    assert ctx.stock_food == facts.ledger.food_stock
    assert ctx.legal_military_actions == {}
    assert ctx.legal_diplomatic_actions == {}


def test_memo_context_for_interior_carries_factions():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.INTERIOR_MINISTER, facts=facts, world=world
    )
    ctx = memo_context_for(view)
    assert ctx.known_faction_names == frozenset(FIXED_FACTION_NAMES)
    assert ctx.stock_manpower == facts.manpower.available
    assert ctx.stock_gold == 0


def test_memo_context_for_war_carries_actions_and_ranges():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.WAR_MINISTER,
        facts=facts,
        world=world,
        advisory_limits=_limits(),
    )
    ctx = memo_context_for(view, world=world)
    assert "HOLD" in ctx.legal_military_actions
    assert ctx.legal_diplomatic_actions == {}
    assert ctx.commitment_ranges["ASSAULT"] == (0.20, 0.60)
    assert ctx.stock_manpower == facts.manpower.available
    assert ctx.mobilize_ratio_default == world.military_constants.mobilize_ratio_default
    assert ctx.mobilize_cost_per_troop == world.military_constants.mobilize_cost_per_troop
    assert ctx.mobilize_stability_cost == world.military_constants.mobilize_stability_cost


def test_memo_context_for_foreign_carries_country_ids():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.FOREIGN_MINISTER,
        facts=facts,
        world=world,
        advisory_limits=_limits(),
    )
    ctx = memo_context_for(view)
    assert ctx.legal_military_actions == {}
    assert ctx.legal_diplomatic_actions
    assert facts.country_id not in ctx.known_country_ids
    assert ctx.known_country_ids


def test_memo_context_rejects_monarch():
    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.MONARCH,
        facts=facts,
        world=world,
        advisory_limits=_limits(),
    )
    raised = False
    try:
        memo_context_for(view)
    except ValueError:
        raised = True
    assert raised


# ---------------------------------------------------------------- 记忆裁剪
def _mem(turn: int, text: str, pred: str | None = None) -> SeatMemoryEntry:
    return SeatMemoryEntry(
        turn=turn, kind="NOTE", text=text, related_prediction_id=pred
    )


def test_prune_drops_expired():
    out = prune_seat_memories(
        [_mem(1, "\u65e7"), _mem(20, "\u65b0")],
        current_turn=20,
        horizon_turns=10,
    )
    assert [e.turn for e in out] == [20]


def test_prune_keeps_expired_when_prediction_pending():
    out = prune_seat_memories(
        [_mem(1, "\u65e7", "P1"), _mem(20, "\u65b0")],
        current_turn=20,
        pending_prediction_ids=frozenset({"P1"}),
        horizon_turns=10,
    )
    assert [e.turn for e in out] == [1, 20]


def test_prune_sorts_recent_first_within_same_priority():
    out = prune_seat_memories(
        [_mem(11, "a"), _mem(15, "b"), _mem(13, "c")],
        current_turn=15,
        horizon_turns=10,
    )
    assert [e.turn for e in out] == [15, 13, 11]


def test_prune_respects_max_entries():
    entries = [_mem(10 + i, f"m{i}") for i in range(10)]
    out = prune_seat_memories(entries, current_turn=20, max_entries=3)
    assert len(out) == 3


def test_prune_respects_max_chars_but_always_keeps_one():
    entries = [_mem(20, "x" * 500), _mem(19, "y" * 500)]
    out = prune_seat_memories(entries, current_turn=20, max_chars=100)
    assert len(out) == 1


def test_prune_rejects_negative_budget():
    raised = False
    try:
        prune_seat_memories([], current_turn=1, max_entries=-1)
    except ValueError:
        raised = True
    assert raised


def test_prune_does_not_mutate_input():
    entries = [_mem(11, "a"), _mem(15, "b")]
    prune_seat_memories(entries, current_turn=15)
    assert [e.turn for e in entries] == [11, 15]


# ---------------------------------------------------------------- 全局地图（产品扩展）
def test_all_minister_prompts_include_the_same_public_global_map():
    """四席共用地图但不改变各自职责事实白名单。"""
    from app.agents.seat_prompt_renderer import render_seat_prompt

    world, facts = _facts()
    views = []
    for seat in (
        CourtSeat.WAR_MINISTER,
        CourtSeat.FINANCE_MINISTER,
        CourtSeat.FOREIGN_MINISTER,
        CourtSeat.INTERIOR_MINISTER,
    ):
        view = compile_court_view(
            seat=seat,
            facts=facts,
            world=world,
            advisory_limits=(
                _limits()
                if seat in (CourtSeat.WAR_MINISTER, CourtSeat.FOREIGN_MINISTER)
                else None
            ),
        )
        system, prompt = render_seat_prompt(view)
        assert system == ""
        assert view.global_map is not None
        assert "全局六边形地图" in view.global_map
        assert "交战接触面" not in view.global_map
        assert prompt.count("【全局地图（公开地形与控制权）】") == 1
        assert view.global_map in prompt
        # 地图仍是仪表盘子区块，不能插入第八个固定提示词段。
        # 必须匹配独立段头：护栏段会先点名 [CONSTRAINTS]，不能用裸 index。
        assert prompt.index("【全局地图（公开地形与控制权）】") < prompt.index(
            "\n[CONSTRAINTS]\n"
        )
        views.append(view)

    assert len({view.global_map for view in views}) == 1


def test_public_minister_map_excludes_derived_war_contact_coordinates():
    """公开地图只给地形/控制权，不能把前线接触坐标泄给四臣。"""
    from unittest.mock import patch

    from app.agents.state_compiler import build_mini_map

    world, facts = _facts()
    with patch(
        "app.agents.state_compiler._mini_map_contested", return_value={(0, 0)}
    ):
        leader_map = build_mini_map(world)
        minister_view = compile_court_view(
            seat=CourtSeat.FINANCE_MINISTER, facts=facts, world=world
        )

    assert leader_map is not None and "交战接触面" in leader_map
    assert minister_view.global_map is not None
    assert "交战接触面" not in minister_view.global_map


def test_interior_context_marks_faction_mood_as_unavailable_and_bounds_predictions():
    """没有机制 16 真值时，模型只能写 NONE，期限也必须在本局内可判。"""
    from app.agents.seat_prompt_renderer import render_seat_prompt

    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.INTERIOR_MINISTER, facts=facts, world=world
    )
    context = memo_context_for(view)
    _, prompt = render_seat_prompt(view)

    assert context.faction_mood_facts_available is False
    assert context.prediction_horizon_turns == facts.max_turns - facts.turn
    assert "FACTION_MOOD 必须写 NONE" in prompt
    assert "本局剩余可观察回合" in prompt


def test_minister_prompt_explains_when_public_map_is_unavailable():
    """无六边形坐标的旧场景不报错，也不得伪造地图。"""
    from dataclasses import replace

    from app.agents.seat_prompt_renderer import render_seat_prompt

    world, facts = _facts()
    view = compile_court_view(
        seat=CourtSeat.FINANCE_MINISTER, facts=facts, world=world
    )
    _, prompt = render_seat_prompt(replace(view, global_map=None))
    assert "当前世界没有可渲染的六边形坐标数据。" in prompt


def test_call_budget_estimate_covers_default_minister_prompts_with_global_map():
    """全局地图加入后，调用预算不得低于默认世界的任一大臣提示词。"""
    from app.agents.seat_prompt_renderer import render_seat_prompt
    from app.agents.tokens import estimate_tokens
    from app.engine.court_decision_service import ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL

    world, facts = _facts()
    rendered_tokens = []
    for seat in (
        CourtSeat.WAR_MINISTER,
        CourtSeat.FINANCE_MINISTER,
        CourtSeat.FOREIGN_MINISTER,
        CourtSeat.INTERIOR_MINISTER,
    ):
        view = compile_court_view(
            seat=seat,
            facts=facts,
            world=world,
            court_state=world.courts[facts.country_id],
            advisory_limits=(
                _limits()
                if seat in (CourtSeat.WAR_MINISTER, CourtSeat.FOREIGN_MINISTER)
                else None
            ),
        )
        _, prompt = render_seat_prompt(view)
        rendered_tokens.append(estimate_tokens(prompt))

    assert max(rendered_tokens) <= ESTIMATED_PROMPT_TOKENS_PER_SEAT_CALL
