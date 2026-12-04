"""B5 closeout acceptance: late seams, complete B rules, API projection and boundaries."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml
import app.domain.court_ruleset as court_ruleset_module

from app.agents.action_validator import ValidationCode, validate
from app.agents.court_state_compiler import _civ_tech_facts, _score_facts_for
from app.agents.court_state_compiler import compile_court_view, compile_state_facts
from app.agents.response_parser import parse
from app.agents.state_compiler import build_legal_actions
from app.agents.lexicon import (
    era_key,
    facility_key,
    legacy_key,
    lookup_term,
    policy_key,
    policy_option_key,
    resource_key,
    tech_key,
)
from app.api._projections import project_country_civ, project_state
from app.api._simulation_ruleset import apply_requested_ruleset
from app.agents.seat_prompt_renderer import (
    _legal_actions_block,
    render_court_memos_block,
    render_seat_prompt,
)
from app.domain import civ
from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.civ import (
    CivAllocation,
    TradeRoute,
    WorksRequest,
    collect_projected_food_need,
    collect_score_facts,
)
from app.domain.court import CourtSeat
from app.domain.enums import (
    FacilityKind,
    MilitaryAction,
    RouteStatus,
    StrategicResource,
    TreatyType,
    Viewpoint,
    WarGoalType,
    WarStatus,
    WorksStatus,
)
from app.domain.hexgrid import grid_neighbors
from app.domain.legacy_policy import declare_reign_goal, parse_policy_rules
from app.domain.models import Agreement, War, WarGoal
from app.domain.relations_ledger import parse_ledger_rules
from app.domain.ruleset import RulesetError, default_rulesets_root, load_ruleset, load_ruleset_by_id
from app.domain.tech import CountryTechState, has_priced_techs, parse_tech_rules
from app.engine.modifier_providers_court import ensure_court_facility_gate
from app.engine import trade
from app.engine.civ_world_hooks import apply_trade_turn
from app.engine.hexwar import apply_blockade_commands
from app.persistence.snapshots import dump_world, load_world
from app.scenarios.loader import load_scenario
from scripts.civ_probe import fresh_world
from scripts.civ_b5_probe import assert_acceptance as assert_b5_acceptance
from scripts.civ_b5_probe import run_probe as run_b5_probe


ROOT = Path(__file__).resolve().parents[2]
CLASSICAL = default_rulesets_root() / "classical"


def _none_paths(value, path: str = "") -> list[str]:
    if value is None:
        return [path or "<root>"]
    if isinstance(value, dict):
        return [
            item
            for key, child in value.items()
            for item in _none_paths(child, f"{path}.{key}" if path else str(key))
        ]
    if isinstance(value, list):
        return [
            item
            for index, child in enumerate(value)
            for item in _none_paths(child, f"{path}[{index}]")
        ]
    return []


def test_b5_all_six_product_rule_files_are_non_null_and_parse() -> None:
    for name in (
        "manifest.yaml", "world.yaml", "tech.yaml", "policy.yaml",
        "ledger.yaml", "lexicon.yaml",
    ):
        raw = yaml.safe_load((CLASSICAL / name).read_text(encoding="utf-8"))
        assert _none_paths(raw) == [], name
    rs = load_ruleset_by_id("classical")
    tech = parse_tech_rules(rs.tech)
    policy = parse_policy_rules(rs.policy)
    ledger = parse_ledger_rules(rs.ledger)
    assert len(tech.eras) == 4 and len(tech.techs) == 12
    assert has_priced_techs(tech) and policy.priced
    assert [spec.cost for spec in tech.techs] == [
        8.0, 9.0, 7.0, 10.0, 11.0, 9.0,
        13.0, 14.0, 11.0, 16.0, 17.0, 14.0,
    ]
    assert len(policy.axes) == 4 and len(policy.legacies) == 3
    assert ledger.warnings == ()


def test_b5_lexicon_resolves_all_48_formal_keys_without_fallback() -> None:
    rs = load_ruleset_by_id("classical")
    tech = parse_tech_rules(rs.tech)
    policy = parse_policy_rules(rs.policy)
    keys = {
        *(facility_key(kind) for kind in FacilityKind),
        *(facility_key(kind, "desc") for kind in FacilityKind),
        *(resource_key(kind) for kind in StrategicResource),
        *(era_key(spec.id) for spec in tech.eras),
        *(tech_key(spec.id) for spec in tech.techs),
        *(policy_key(axis.id) for axis in policy.axes),
        *(
            policy_option_key(axis.id, option.id)
            for axis in policy.axes for option in axis.options
        ),
        *(legacy_key(spec.id) for spec in policy.legacies),
    }
    assert len(keys) == 48
    hits = [lookup_term(key, lexicon=rs.lexicon) for key in sorted(keys)]
    assert all(hit.resolved_from == "LEXICON" and hit.warnings == () for hit in hits)


def test_classical_and_modern_lexicons_render_same_seven_sections_with_new_terms() -> None:
    classical = load_ruleset_by_id("classical")
    modern_fixture = load_ruleset(
        ROOT / "backend/tests/fixtures/rulesets/modern_min"
    )
    tech = parse_tech_rules(classical.tech)
    policy = parse_policy_rules(classical.policy)
    keys = {
        *(facility_key(kind) for kind in FacilityKind),
        *(facility_key(kind, "desc") for kind in FacilityKind),
        *(resource_key(kind) for kind in StrategicResource),
        *(era_key(spec.id) for spec in tech.eras),
        *(tech_key(spec.id) for spec in tech.techs),
        *(policy_key(axis.id) for axis in policy.axes),
        *(
            policy_option_key(axis.id, option.id)
            for axis in policy.axes for option in axis.options
        ),
        *(legacy_key(spec.id) for spec in policy.legacies),
    }
    modern_hits = [
        lookup_term(key, lexicon=modern_fixture.lexicon) for key in sorted(keys)
    ]
    assert len(keys) == 48
    assert all(
        hit.resolved_from == "LEXICON" and hit.warnings == ()
        for hit in modern_hits
    )

    world = fresh_world(turns=50, seed=20250206)
    country_id = sorted(world.countries)[0]
    world.country_tech[country_id] = CountryTechState(
        era="era_1", era_entered_turn=0
    )
    declare_reign_goal(
        world,
        country_id,
        "ordered_prosperity",
        turn=0,
        rules=policy,
    )
    facts = compile_state_facts(country_id=country_id, world=world, turn=1)
    sentinel = object()
    previous = court_ruleset_module._RULESET_CACHE.get("classical", sentinel)
    prompts: list[str] = []
    try:
        for lexicon in (classical.lexicon, modern_fixture.lexicon):
            court_ruleset_module._RULESET_CACHE["classical"] = classical.model_copy(
                update={"lexicon": lexicon}
            )
            view = compile_court_view(
                seat=CourtSeat.INTERIOR_MINISTER,
                facts=facts,
                world=world,
                court_state=world.courts[country_id],
            )
            prompts.append(render_seat_prompt(view)[1])
    finally:
        if previous is sentinel:
            court_ruleset_module._RULESET_CACHE.pop("classical", None)
        else:
            court_ruleset_module._RULESET_CACHE["classical"] = previous

    markers = (
        "[ROLE]",
        "[OUTPUT_PROTOCOL]",
        "[MEMORY]",
        "[HOME_DASHBOARD]",
        "[CONSTRAINTS]",
        "[QUESTION]",
        "[REMINDER]",
    )
    for prompt in prompts:
        lines = prompt.splitlines()
        assert all(lines.count(marker) == 1 for marker in markers)
        assert [lines.index(marker) for marker in markers] == sorted(
            lines.index(marker) for marker in markers
        )
    assert prompts[0] != prompts[1]
    assert "邦国初兴" in prompts[0]
    assert "制度奠基期" in prompts[1]


def test_xa2_score_facts_are_ranked_and_split_by_seat() -> None:
    world = fresh_world(turns=50, seed=20250206)
    scores = collect_score_facts(world, 1)
    assert len(scores) == len(world.countries)
    assert [item.rank for item in scores] == list(range(1, len(scores) + 1))
    shapes = {
        CourtSeat.WAR_MINISTER: {"country_id", "territory", "total", "rank"},
        CourtSeat.FINANCE_MINISTER: {
            "country_id", "territory", "development", "economy", "total", "rank"
        },
        CourtSeat.FOREIGN_MINISTER: {"country_id", "total", "rank"},
        CourtSeat.INTERIOR_MINISTER: {
            "country_id", "territory", "development", "total", "rank"
        },
        CourtSeat.MONARCH: {
            "country_id", "territory", "development", "economy", "total", "rank"
        },
    }
    for seat, expected in shapes.items():
        visible = _score_facts_for(world, seat)
        assert visible and set(vars(visible[0])) == expected


def test_xa3_food_need_uses_a_source_and_never_fabricates_zero() -> None:
    world = fresh_world(turns=50, seed=20250206)
    for country_id in sorted(world.countries):
        assert collect_projected_food_need(world, country_id) > 0.0
    renderer = (ROOT / "backend/app/agents/seat_prompt_renderer.py").read_text(encoding="utf-8")
    assert "民食预计值" in renderer
    assert "本席手上没有民食需求量的算法" not in renderer


def test_xa3_finance_prompt_receives_the_real_food_projection() -> None:
    world = fresh_world(turns=50, seed=20250206)
    country_id = sorted(world.countries)[0]
    facts = compile_state_facts(country_id=country_id, world=world, turn=1)
    view = compile_court_view(
        seat=CourtSeat.FINANCE_MINISTER,
        facts=facts,
        world=world,
        court_state=world.courts[country_id],
    )
    prompt = render_seat_prompt(view)[1]
    assert "【民食预计】" in prompt
    assert "本回合预计民食 470.00" in prompt
    assert "不得把未知或缺粮恒写成 0" in prompt


def test_b5_fifty_turn_probe_meets_all_balance_anchors() -> None:
    report = run_b5_probe(turns=50, seed=20250206)
    assert_b5_acceptance(report)
    assert sum(
        "first_to_tech" in legacies
        for legacies in report["legacies"].values()
    ) == 1


def test_b5_api_projects_full_own_values_but_not_foreign_secrets() -> None:
    world = fresh_world(turns=50, seed=20250206)
    own = sorted(world.countries)[0]
    full = project_country_civ(world, own, full=True)
    public = project_country_civ(world, own, full=False)
    assert full is not None and full["ruleset_id"] == "classical"
    assert {"policy_axes", "works_queue", "ledger_entries", "trade_routes"} <= set(full)
    assert public is not None and set(public) <= {"ruleset_id", "era_id", "era_term"}
    projected = project_state(world, Viewpoint.GOD_VIEW, None)
    assert projected["countries"][own]["civ"]["ruleset_id"] == "classical"
    assert any("civ" in cell for cell in projected["hex_grid"].values())


def test_compatibility_projection_omits_civ_even_if_old_containers_exist() -> None:
    world = fresh_world(turns=50, seed=20250206)
    world.ruleset_id = ""
    projected = project_state(world, Viewpoint.GOD_VIEW, None)
    assert all("civ" not in country for country in projected["countries"].values())
    assert all("civ" not in cell for cell in projected["hex_grid"].values())


def test_b_owned_python_never_directly_imports_a_engine_modules() -> None:
    banned = {
        "app.engine.economy", "app.engine.scoring", "app.engine.mobilization",
        "app.engine.population", "app.engine.construction", "app.engine.trade",
    }
    paths = [
        ROOT / "backend/app/agents/court_state_compiler.py",
        ROOT / "backend/app/agents/seat_prompt_renderer.py",
        ROOT / "backend/app/engine/civ_court_hooks.py",
        ROOT / "backend/app/engine/court_decision_service.py",
        ROOT / "backend/app/domain/tech.py",
        ROOT / "backend/app/domain/legacy_policy.py",
        ROOT / "backend/app/domain/relations_ledger.py",
    ]
    found: list[str] = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "") in banned:
                found.append(f"{path.name}:{node.lineno}:{node.module}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in banned:
                        found.append(f"{path.name}:{node.lineno}:{alias.name}")
    assert found == []


def test_xa4_blockade_routes_enter_legal_actions_and_war_prompt() -> None:
    world = fresh_world(turns=50, seed=20250206)
    country_ids = sorted(world.countries)
    outsider = country_ids[2]
    pair = f"{country_ids[0]}|{country_ids[1]}"
    # D-216：合法列表只收“与路线成员交战 + 已有邻接驻军”的路线。
    path_cell = next(
        cell
        for cell in sorted(world.hex_grid.values(), key=lambda item: item.key)
        if any(
            neighbor.controller_country_id == outsider
            for neighbor in grid_neighbors(world.hex_grid, cell)
        )
    )
    garrison_cell = next(
        neighbor
        for neighbor in grid_neighbors(world.hex_grid, path_cell)
        if neighbor.controller_country_id == outsider
    )
    garrison_cell.garrison = 5
    world.wars["xa4-war"] = War(
        id="xa4-war", attackers=[outsider], defenders=[country_ids[0]],
        casus_belli="blockade legality", start_turn=1, status=WarStatus.ACTIVE,
        war_goals=[WarGoal(
            type=WarGoalType.REGIME_PRESSURE,
            target_country_id=country_ids[0],
        )],
    )
    path = [path_cell.key]
    world.trade_routes = [
        TradeRoute(
            route_id=f"route-{index}",
            pair_key=pair,
            path_cell_keys=path,
            status=RouteStatus.OPEN,
            base_value=30.0,
        )
        for index in (5, 3, 1, 0, 4, 2)
    ]

    actions = build_legal_actions(outsider, world)
    military = dict(actions.main_military)
    assert military[MilitaryAction.BLOCKADE.value] == [
        "route-0", "route-1", "route-2", "route-3", "route-4"
    ]
    assert actions.blockade_targets_truncated == 1
    assert all(pair in line for line in actions.blockade_target_notes)
    prompt = _legal_actions_block(actions, seat=CourtSeat.WAR_MINISTER)
    assert "BLOCKADE: route-0, route-1, route-2, route-3, route-4" in prompt
    assert "另有 1 条合法路线" in prompt

    # B 只能调用 A 的投影接口，不得直接把世界容器变成第二真源。
    compiler = ast.parse(
        (ROOT / "backend/app/agents/state_compiler.py").read_text(encoding="utf-8")
    )
    assert not any(
        isinstance(node, ast.Attribute) and node.attr == "trade_routes"
        for node in ast.walk(compiler)
    )


def test_xa5_request_override_distinguishes_none_blank_and_nonempty() -> None:
    scenario = load_scenario(ROOT / "scenarios/default_world.yaml").scenario.model_copy(
        update={"ruleset_id": "classical"}
    )
    calls: list[str] = []

    untouched = apply_requested_ruleset(scenario, None, loader=calls.append)
    blank = apply_requested_ruleset(scenario, "", loader=calls.append)
    enabled = apply_requested_ruleset(scenario, "classical", loader=calls.append)

    assert untouched is scenario and untouched.ruleset_id == "classical"
    assert blank is not scenario and blank.ruleset_id == ""
    assert enabled.ruleset_id == "classical"
    assert calls == ["classical"]
    source = (ROOT / "backend/app/api/simulations.py").read_text(encoding="utf-8")
    assert "ruleset_id: Optional[str] = None" in source
    assert "ruleset_id: Optional[str] = Field(default=None, min_length=1)" not in source


def test_xa5_request_cannot_enable_step2_without_step1() -> None:
    scenario = load_scenario(ROOT / "scenarios/default_world.yaml").scenario.model_copy(
        update={"court_enabled": False, "ruleset_id": ""}
    )
    calls: list[str] = []

    with pytest.raises(RulesetError) as exc:
        apply_requested_ruleset(scenario, "classical", loader=calls.append)

    assert calls == []
    assert "requires court_enabled=true" in str(exc.value)
    assert scenario.ruleset_id == ""


def test_xa5_invalid_nonempty_ruleset_fails_before_scenario_is_overridden() -> None:
    scenario = load_scenario(ROOT / "scenarios/default_world.yaml").scenario
    before = scenario.model_dump_json()
    calls: list[str] = []

    def reject(ruleset_id: str) -> object:
        calls.append(ruleset_id)
        raise OSError("fixture ruleset is unavailable")

    with pytest.raises(OSError):
        apply_requested_ruleset(scenario, "missing-ruleset", loader=reject)

    assert calls == ["missing-ruleset"]
    assert scenario.model_dump_json() == before

    # FastAPI 本身不在最小沙箱里；以源码门禁钉死「加载异常 -> HTTP 400」接缝。
    source = (ROOT / "backend/app/api/simulations.py").read_text(encoding="utf-8")
    assert "sc = apply_requested_ruleset(sc, body.ruleset_id)" in source
    assert "except (RulesetError, OSError) as exc:" in source
    assert "status_code=400" in source


def test_xa5_snapshot_restore_obeys_only_the_saved_ruleset_id() -> None:
    world = fresh_world(turns=50, seed=20250206)
    world.ruleset_id = ""
    payload = dump_world(world)

    # 另一次「建局请求」即使选择 classical，也不能污染这份旧局快照的读档。
    scenario = load_scenario(ROOT / "scenarios/default_world.yaml").scenario
    assert apply_requested_ruleset(scenario, "classical").ruleset_id == "classical"

    restored = load_world(payload)
    assert restored.ruleset_id == ""
    assert dump_world(restored) == payload


def test_d192_product_tech_unlock_changes_same_works_request_from_locked_to_queued() -> None:
    world = fresh_world(turns=50, seed=20250206)
    ensure_court_facility_gate()
    country_id = sorted(world.countries)[0]
    state = CountryTechState(era="era_1", era_entered_turn=0)
    world.country_tech[country_id] = state
    cell_key = sorted(
        key
        for key, cell in world.hex_grid.items()
        if cell.controller_country_id == country_id and key in world.cell_state
    )[0]
    world.cell_state[cell_key].facilities = []
    world.cell_state[cell_key].facility_slots = max(
        1, world.cell_state[cell_key].facility_slots
    )
    request = WorksRequest(
        facility=FacilityKind.WORKSHOP, cell_key=cell_key, priority=1
    )
    allocation = CivAllocation(turn=1, works_gold=10000.0)

    locked = civ.plan_works(world, country_id, [request], allocation)
    assert len(locked) == 1
    assert locked[0].status is WorksStatus.BLOCKED
    assert locked[0].blocked_reason == civ.BLOCK_GATE_LOCKED

    state.unlocked = ["era_1_tech_b"]
    queued = civ.plan_works(world, country_id, [request], allocation)
    assert len(queued) == 1
    assert queued[0].status is WorksStatus.QUEUED


def test_d196_same_seed_first_monarch_prompt_changes_with_reign_goal() -> None:
    ruleset = load_ruleset_by_id("classical")
    policy = parse_policy_rules(ruleset.policy)
    tech = parse_tech_rules(ruleset.tech)
    worlds = [fresh_world(turns=50, seed=20250206) for _ in range(2)]
    country_id = sorted(worlds[0].countries)[0]
    goals = ("ordered_prosperity", "learned_peace")
    blocks: list[str] = []
    for world, goal_id in zip(worlds, goals):
        declare_reign_goal(world, country_id, goal_id, turn=0, rules=policy)
        world.country_tech[country_id] = CountryTechState(
            era=tech.eras[0].id, era_entered_turn=0
        )
        facts = _civ_tech_facts(world, country_id, CourtSeat.MONARCH)
        blocks.append(render_court_memos_block([], civ_tech=facts))

    assert blocks[0] != blocks[1]
    assert "ordered_prosperity" in blocks[0]
    assert "learned_peace" in blocks[1]
    assert "【当前国策】" in blocks[0] and "【当前国策】" in blocks[1]


def _d193_blockade_replay(seed: int) -> tuple:
    """跑一遍 B 决策入口 → A 路线状态/收入的三回合接缝。"""
    world = fresh_world(turns=50, seed=seed)
    world.agreements.clear()
    world.wars.clear()
    world.trade_routes = []
    world.blockades.clear()
    for cell in world.hex_grid.values():
        cell.garrison = 0
    for state in world.cell_state.values():
        state.facilities = []

    a, b = sorted(world.countries)[:2]
    cells = {
        cid: sorted(
            key
            for key, cell in world.hex_grid.items()
            if cell.controller_country_id == cid and key in world.cell_state
        )
        for cid in (a, b)
    }
    world.cell_state[cells[a][0]].facilities = [FacilityKind.MARKET]
    world.cell_state[cells[b][0]].facilities = [FacilityKind.MARKET]
    world.agreements["d193-trade"] = Agreement(
        id="d193-trade",
        type=TreatyType.TRADE,
        parties=[a, b],
        start_turn=0,
        active=True,
    )

    apply_trade_turn(world, 1)
    assert len(world.trade_routes) == 1
    route = world.trade_routes[0]
    route_id = route.route_id
    path = list(route.path_cell_keys)
    statuses = [route.status.value]
    incomes = [trade.country_route_income(world, a, 1)[0]]

    # 选一国：不控制路径格，但有一个本国格与路径相邻。这样宣战不会改路，测到的
    # 才是封锁而不是绕路/断路。
    on_path = {
        world.hex_grid[key].controller_country_id
        for key in path
        if key in world.hex_grid
    }
    candidates: dict[str, str] = {}
    for key in path:
        cell = world.hex_grid[key]
        for neighbor in sorted(grid_neighbors(world.hex_grid, cell), key=lambda c: c.key):
            cid = neighbor.controller_country_id
            if (
                cid
                and cid not in {a, b}
                and cid not in on_path
                and neighbor.key not in path
            ):
                candidates.setdefault(cid, neighbor.key)
    assert candidates
    blockader = sorted(candidates)[0]
    garrison_key = candidates[blockader]
    world.wars["d193-war"] = War(
        id="d193-war",
        attackers=[blockader],
        defenders=[a],
        casus_belli="D193 fixture",
        war_goals=[
            WarGoal(type=WarGoalType.REGIME_PRESSURE, target_country_id=a)
        ],
        start_turn=1,
        status=WarStatus.ACTIVE,
    )

    world.hex_grid[garrison_key].garrison = 5
    actions = build_legal_actions(blockader, world)
    assert route_id in dict(actions.main_military)[MilitaryAction.BLOCKADE.value]
    decision = parse(
        f"<DECISION>\nMAIN_ACTION: BLOCKADE\nTARGET: {route_id}\n</DECISION>"
    )
    command = validate(
        decision,
        world=world,
        country_id=blockader,
        turn=1,
        source_agent_call_id="d193",
    )
    assert command.military[0].action is MilitaryAction.BLOCKADE
    assert command.military[0].target_id == route_id
    assert len(ValidationCode) == 16

    blockade_events, _ = apply_blockade_commands(
        world, 1, {blockader: command}
    )
    assert [event.type for event in blockade_events] == ["military.blockade_applied"]
    assert len(world.blockades) == 1

    apply_trade_turn(world, 2)
    statuses.append(world.trade_routes[0].status.value)
    incomes.append(trade.country_route_income(world, a, 2)[0])
    blocked_by = tuple(world.trade_routes[0].blocked_by)

    # 邻接敌军继续驻扎，但没有 T=2 的新 BLOCKADE 命令：T=3 必须自动恢复。
    apply_trade_turn(world, 3)
    statuses.append(world.trade_routes[0].status.value)
    incomes.append(trade.country_route_income(world, a, 3)[0])
    return route_id, tuple(statuses), tuple(incomes), blocked_by


def test_d193_blockade_cross_seam_falls_then_recovers_and_replays_identically() -> None:
    first = _d193_blockade_replay(20250206)
    second = _d193_blockade_replay(20250206)
    assert first == second
    _route_id, statuses, incomes, blocked_by = first
    assert statuses == ("OPEN", "BLOCKADED", "OPEN")
    assert incomes[0] > incomes[1] < incomes[2]
    assert incomes[0] == incomes[2]
    assert blocked_by


def test_d216_stale_blockade_command_emits_structured_no_effect_without_mark():
    world = fresh_world(turns=5, seed=20260826, simulation_id="d216-stale")
    cid = sorted(world.countries)[0]
    command = TurnCommandSet(
        turn=2,
        country_id=cid,
        military=[MilitaryCommand(
            action=MilitaryAction.BLOCKADE,
            target_id="route-that-expired-before-combat",
        )],
        source_agent_call_id="d216-stale-command",
    )
    events, next_seq = apply_blockade_commands(
        world, 2, {cid: command}, seq_start=7
    )
    assert next_seq == 8
    assert len(events) == 1
    event = events[0]
    assert event.type == "military.blockade_no_effect"
    assert event.sequence == 7
    assert event.numeric_impact == {
        "reason": "route_not_found",
        "route_id": "route-that-expired-before-combat",
    }
    assert world.blockades == {}
    assert len(ValidationCode) == 16
