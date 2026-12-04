"""D-215 / D-218 frozen-contract acceptance tests."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from app.api._projections import project_court_minute, project_state
from app.domain.court_memos import AdvisoryLimits
from app.domain.enums import TreatyType, Viewpoint
from app.domain.legacy_policy import (
    ReignGoal,
    ReignGoalSpec,
    ensure_policy_state,
    evaluate_reign_goals,
    policy_rules,
)
from app.domain.models import Agreement
from app.domain.modifiers import (
    Modifier,
    ModifierKind,
    ModifierScope,
    ModifierSource,
    prepare_modifier_clamp_events,
    resolve,
    resolve_for_world,
)
from app.domain.ruleset import load_ruleset_by_id
from app.engine.civ_court_hooks import run_court_aftermath_hook
from app.engine.court_minutes import build_court_minute
from app.engine.scoring import compute_scores
from app.persistence.snapshots import dump_world, load_world
from scripts.civ_probe import fresh_world


ROOT = Path(__file__).resolve().parents[2]


def _score_numbers(world, turn: int) -> dict[str, tuple[float, float, float, float]]:
    return {
        item.country_id: (
            item.territory_points,
            item.development_points,
            item.economy_points,
            item.score,
        )
        for item in compute_scores(world, turn).entries
    }


def test_d215_all_metrics_terminal_idempotent_score_snapshot_api_and_minute():
    world = fresh_world(turns=10, seed=215, simulation_id="d215-all-metrics")
    world.simulation.current_turn = 10
    ids = sorted(world.countries)
    base = policy_rules(world)
    assert base is not None
    region_id = next(
        rid for rid, region in sorted(world.regions.items())
        if region.controller_country_id == ids[2]
    )
    extra = (
        ReignGoalSpec(
            id="region_goal", condition_type="region_controlled", target_id=region_id
        ),
        ReignGoalSpec(
            id="allies_goal", condition_type="allies_at_least", target_value=1.0
        ),
    )
    rules = replace(base, reign_goals=base.reign_goals + extra)
    assignments = {
        ids[0]: "ordered_prosperity",
        ids[1]: "learned_peace",
        ids[2]: "region_goal",
        ids[3]: "allies_goal",
    }
    for cid, goal_id in assignments.items():
        state = ensure_policy_state(world, cid, turn=0, rules=rules)
        state.reign_goal = ReignGoal(goal_id=goal_id, stated_turn=0)
    world.countries[ids[0]].treasury = 1200
    ensure_policy_state(world, ids[1], turn=0, rules=rules).peace_since_turn = 0
    world.agreements["d215-alliance"] = Agreement(
        id="d215-alliance",
        type=TreatyType.ALLIANCE,
        parties=[ids[3], ids[4]],
        start_turn=1,
        active=True,
    )

    assert evaluate_reign_goals(world, 9, rules) == ()
    before = _score_numbers(world, 10)
    results = evaluate_reign_goals(world, 10, rules)
    by_id = {result.country_id: result for result in results}
    assert by_id[ids[0]].metric == "treasury_at_least" and by_id[ids[0]].fulfilled
    assert by_id[ids[1]].metric == "peace_years" and not by_id[ids[1]].fulfilled
    assert by_id[ids[2]].metric == "region_controlled" and by_id[ids[2]].fulfilled
    assert by_id[ids[3]].metric == "allies_at_least" and by_id[ids[3]].fulfilled
    assert all(
        ensure_policy_state(world, cid, turn=10, rules=rules).reign_goal.fulfilled
        is by_id[cid].fulfilled
        for cid in assignments
    )
    after = _score_numbers(world, 10)
    assert before == after
    board = compute_scores(world, 10).to_dict()
    row = next(item for item in board["entries"] if item["country_id"] == ids[0])
    assert row["reign_goal_id"] == "ordered_prosperity"
    assert row["reign_goal_fulfilled"] is True

    frozen = by_id[ids[0]].model_dump(mode="json")
    world.countries[ids[0]].treasury = 0
    replay = {item.country_id: item for item in evaluate_reign_goals(world, 10, rules)}
    assert replay[ids[0]].model_dump(mode="json") == frozen
    restored = load_world(dump_world(world))
    assert restored.reign_goal_results[ids[0]].model_dump() == world.reign_goal_results[ids[0]].model_dump()

    god = project_state(world, Viewpoint.GOD_VIEW, None)
    own = project_state(world, Viewpoint.COUNTRY_VIEW, ids[0])
    assert len(god["reign_goal_results"]) == len(world.reign_goal_results)
    assert [item["country_id"] for item in own["reign_goal_results"]] == [ids[0]]

    # Actual AFTERMATH bridge: default terminal goal -> fixed minute section 4 line.
    minute_world = fresh_world(turns=1, seed=216, simulation_id="d215-minute")
    minute_world.simulation.current_turn = 1
    cid = sorted(minute_world.countries)[0]
    minute_world.countries[cid].treasury = 1300
    run_court_aftermath_hook(minute_world, 1)
    minute = build_court_minute(
        simulation_id=minute_world.simulation.id,
        country_id=cid,
        turn=1,
        session_id="d215-session",
        seat_results={},
        limits=AdvisoryLimits(),
        ruling=None,
        official_command_id="d215-command",
    )
    assert "本朝之志" in minute.reign_goal_result_line
    assert project_court_minute(minute)["reign_goal_result_line"] == minute.reign_goal_result_line


def test_d218_clamp_event_exact_arithmetic_identity_dedupe_bounds_snapshot_and_visibility():
    world = fresh_world(turns=10, seed=218, simulation_id="d218-clamps")
    world.simulation.current_turn = 5
    ruleset = load_ruleset_by_id("classical")
    cid, other = sorted(world.countries)[:2]
    scope = [
        (ModifierScope.CELL, "cell-z"),
        (ModifierScope.WORLD, "ignored"),
        (ModifierScope.COUNTRY, cid),
        (ModifierScope.REGION, "region-z"),
        (ModifierScope.COUNTRY, "duplicate-must-not-win"),
    ]
    mods = [
        Modifier(
            kind=ModifierKind.FOOD_YIELD,
            source=ModifierSource.TECH,
            source_id="z-source",
            scope=ModifierScope.COUNTRY,
            scope_id=cid,
            add=100.0,
        ),
        Modifier(
            kind=ModifierKind.FOOD_YIELD,
            source=ModifierSource.ERA,
            source_id="a-source",
            scope=ModifierScope.WORLD,
            add=1.0,
        ),
    ]
    frozen = resolve(1.0, ModifierKind.FOOD_YIELD, scope, mods, ruleset)
    wrapped = resolve_for_world(
        world, 5, 1.0, ModifierKind.FOOD_YIELD, scope, mods, ruleset
    )
    assert wrapped.model_dump() == frozen.model_dump()
    assert wrapped.clamped and wrapped.value == 80.0
    assert len(world.modifier_clamp_events) == 1
    event = world.modifier_clamp_events[0]
    assert len(event.event_id) == 64
    int(event.event_id, 16)
    assert event.scope_path == [
        "WORLD", f"COUNTRY:{cid}", "REGION:region-z", "CELL:cell-z"
    ]
    assert event.raw_value == wrapped.clamp_payload()["raw_value"]
    assert event.clamped_value == wrapped.value
    assert event.source_ids == wrapped.clamp_payload()["source_ids"]

    # Same canonical clamp is one event; a self-unrelated country event is separate.
    resolve_for_world(world, 5, 1.0, ModifierKind.FOOD_YIELD, scope, mods, ruleset)
    assert len(world.modifier_clamp_events) == 1
    other_scope = [(ModifierScope.WORLD, ""), (ModifierScope.COUNTRY, other)]
    other_mod = [
        Modifier(
            kind=ModifierKind.FOOD_YIELD,
            source=ModifierSource.TECH,
            source_id="other-source",
            scope=ModifierScope.COUNTRY,
            scope_id=other,
            add=100.0,
        )
    ]
    resolve_for_world(
        world, 5, 1.0, ModifierKind.FOOD_YIELD, other_scope, other_mod, ruleset
    )
    assert len(world.modifier_clamp_events) == 2

    restored = load_world(dump_world(world))
    assert [item.model_dump() for item in restored.modifier_clamp_events] == [
        item.model_dump() for item in world.modifier_clamp_events
    ]
    god = project_state(world, Viewpoint.GOD_VIEW, None)
    own = project_state(world, Viewpoint.COUNTRY_VIEW, cid)
    assert len(god["modifier_clamp_events"]) == 2
    assert len(own["modifier_clamp_events"]) == 1
    assert f"COUNTRY:{cid}" in own["modifier_clamp_events"][0]["scope_path"]

    prepare_modifier_clamp_events(world, 6)
    assert world.modifier_clamp_events == []
    world.ruleset_id = ""
    resolve_for_world(world, 6, 100.0, ModifierKind.FOOD_YIELD, scope, mods, ruleset)
    assert world.modifier_clamp_events == []

    # D-218 audit data must not be a minister fact source.
    prompt_sources = (
        (ROOT / "backend/app/agents/court_state_compiler.py").read_text()
        + (ROOT / "backend/app/agents/seat_prompt_renderer.py").read_text()
    )
    assert "modifier_clamp_events" not in prompt_sources

def test_agent_b_audit_has_no_duplicate_top_level_definitions_or_scoring_policy_import():
    import ast
    from collections import Counter

    duplicates: list[str] = []
    for source in sorted((ROOT / "backend/app").rglob("*.py")):
        tree = ast.parse(source.read_text(), filename=str(source))
        names = [
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ]
        duplicates.extend(
            f"{source.relative_to(ROOT)}:{name}"
            for name, count in Counter(names).items()
            if count > 1
        )
    assert duplicates == []
    scoring = ast.parse((ROOT / "backend/app/engine/scoring.py").read_text())
    assert not any(
        isinstance(node, ast.ImportFrom)
        and (node.module or "").endswith("legacy_policy")
        for node in ast.walk(scoring)
    )

