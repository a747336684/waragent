"""A6 world-balance acceptance, replay, time-scale, size, and performance guards."""
from __future__ import annotations

import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.domain import civ  # noqa: E402
from app.domain.hexgrid import hex_key  # noqa: E402
from app.domain.models import Simulation  # noqa: E402
from app.domain.modifiers import turn_modifiers  # noqa: E402
from app.domain.ruleset import load_ruleset_by_id  # noqa: E402
from app.domain.world import WorldState  # noqa: E402
from app.engine import economy, modifier_providers_world as mpw  # noqa: E402
from app.engine.civ_world_hooks import (  # noqa: E402
    advance_construction,
    apply_cell_taxation,
    apply_population_turn,
    apply_trade_turn,
)
from app.engine.population import reset_population_state  # noqa: E402
from app.engine.registry_bootstrap import (  # noqa: E402
    bootstrap_registries,
    reset_registries,
)
from app.persistence.snapshots import dump_world  # noqa: E402
from app.scenarios.loader import load_scenario  # noqa: E402
from scripts.civ_probe import (  # noqa: E402
    assert_acceptance,
    fresh_world,
    run_probe,
)

RULESET_ROOT = REPO_ROOT / "scenarios" / "rulesets"
MODERN_ROOT = REPO_ROOT / "backend" / "tests" / "fixtures" / "rulesets"
SCENARIO = REPO_ROOT / "scenarios" / "default_world.yaml"
GENERATED_SCENARIO = (
    REPO_ROOT / "backend" / "app" / "scenarios" / "default_world.yaml"
)
_PROBE_CACHE = None


def _probe():
    global _PROBE_CACHE
    if _PROBE_CACHE is None:
        _PROBE_CACHE = run_probe()
    return _PROBE_CACHE


def _none_paths(value, path: str = "") -> list[str]:
    if value is None:
        return [path or "<root>"]
    if isinstance(value, dict):
        out: list[str] = []
        for key, child in value.items():
            out.extend(_none_paths(child, f"{path}.{key}" if path else str(key)))
        return out
    if isinstance(value, list):
        out = []
        for index, child in enumerate(value):
            out.extend(_none_paths(child, f"{path}[{index}]"))
        return out
    return []


def test_a_side_release_ruleset_contains_no_null_values() -> None:
    for name in ("manifest.yaml", "world.yaml"):
        value = yaml.safe_load(
            (RULESET_ROOT / "classical" / name).read_text(encoding="utf-8")
        )
        assert _none_paths(value) == [], name


def test_default_world_generated_mirror_is_byte_identical() -> None:
    assert SCENARIO.is_file()
    assert GENERATED_SCENARIO.is_file()
    assert GENERATED_SCENARIO.read_bytes() == SCENARIO.read_bytes()


def test_world_balance_probe_hard_acceptance_and_fresh_replay() -> None:
    first = _probe()
    second = run_probe()
    assert first.canonical_world_json == second.canonical_world_json
    assert first.report["canonical_world_sha256"] == second.report[
        "canonical_world_sha256"
    ]
    assert_acceptance(first.report)

    peace = first.report["peaceful"]
    metrics = first.report["metrics"]
    assert 4 <= peace["completed_facilities"] <= 8
    assert 2.0 <= peace["population_ratio"] <= 4.0
    assert 0.60 <= peace["population_capacity_ratio"] <= 0.85
    assert 0.10 <= metrics["peace_trade_share_of_gross_fiscal"] <= 0.30
    assert 0.10 <= metrics["blockade_fiscal_shock"] <= 0.20


def test_classical_50_turn_snapshot_payload_budget() -> None:
    sizes = _probe().report["snapshot_bytes"]
    assert sizes["first"] < 250_000
    assert sizes["last"] < 300_000
    assert sizes["growth_ratio"] < 1.10


def test_modern_min_quarter_year_ten_turn_difference_and_200_turn_budget(
    monkeypatch,
) -> None:
    classical = load_ruleset_by_id("classical")
    modern = load_ruleset_by_id("modern_min", MODERN_ROOT)
    assert modern.turn_span_years == 0.25
    assert modern.turns_for(1.0) == 4
    assert modern.per_turn(0.02) == 0.005

    def ten_turn_population(ruleset) -> float:
        value = 100_000.0
        annual = float(ruleset.population.base_growth_per_year)
        for _ in range(10):
            value *= 1.0 + ruleset.per_turn(annual)
        return value

    assert ten_turn_population(classical) != ten_turn_population(modern)

    original_ruleset_of = mpw._ruleset_of
    monkeypatch.setattr(
        mpw,
        "_ruleset_of",
        lambda world: modern
        if world.ruleset_id == "modern_min"
        else original_ruleset_of(world),
    )
    reset_registries()
    reset_population_state()
    civ._RULESET_CACHE["modern_min"] = modern
    bootstrap_registries()
    try:
        source = load_scenario(SCENARIO).scenario
        scenario = source.model_copy(
            update={
                "ruleset_id": "modern_min",
                "world_schema_version": 1,
                "turn_span_years": modern.turn_span_years,
            }
        )
        simulation = Simulation(
            id="modern-min-200",
            scenario_id="modern-min",
            max_turns=200,
            random_seed=20260728,
            created_at=datetime(2026, 7, 28, tzinfo=UTC),
        )
        world = WorldState.from_scenario(simulation, scenario)
        first_size = len(dump_world(world).encode("utf-8"))
        snapshot_curve = {0: first_size}
        for turn in range(1, 201):
            world.simulation.current_turn = turn
            turn_modifiers(world, turn)
            seq = 0
            seq += len(apply_population_turn(world, turn, seq))
            seq += len(apply_cell_taxation(world, turn, seq))
            seq += len(apply_trade_turn(world, turn, seq))
            seq += len(advance_construction(world, turn, seq))
            world, events = economy.apply_upkeep(world, turn, seq_start=seq)
            assert events
            if turn % 50 == 0:
                snapshot_curve[turn] = len(dump_world(world).encode("utf-8"))
        last_size = len(dump_world(world).encode("utf-8"))
        assert set(snapshot_curve) == {0, 50, 100, 150, 200}
        assert first_size < 250_000
        assert all(size < 300_000 for size in snapshot_curve.values())
        assert max(snapshot_curve.values()) - min(snapshot_curve.values()) < 20_000
        assert last_size / first_size < 1.10
    finally:
        civ._RULESET_CACHE.pop("modern_min", None)
        reset_registries()
        reset_population_state()


def test_one_turn_upkeep_for_over_one_thousand_cells_stays_in_budget() -> None:
    world = fresh_world(turns=1, seed=20260728, simulation_id="a6-perf-1024")
    country_id = sorted(world.countries)[0]
    region_id = world.countries[country_id].capital_region_id
    template_cell = next(iter(world.hex_grid.values()))
    template_state = next(iter(world.cell_state.values()))
    grid = {}
    states = {}
    for index in range(1024):
        q, r = index % 32, index // 32
        key = hex_key(q, r)
        grid[key] = template_cell.model_copy(
            deep=True,
            update={
                "q": q,
                "r": r,
                "region_id": region_id,
                "owner_country_id": country_id,
                "controller_country_id": country_id,
            },
        )
        states[key] = template_state.model_copy(
            deep=True,
            update={
                "cell_key": key,
                "population": 1000,
                "facilities": [],
            },
        )
    world.hex_grid = grid
    world.cell_state = states
    world.agreements.clear()
    world.trade_routes.clear()
    world.works_queue.clear()
    world.civ_allocation.clear()

    started = time.perf_counter()
    turn_modifiers(world, 1)
    seq = 0
    seq += len(apply_population_turn(world, 1, seq))
    seq += len(apply_cell_taxation(world, 1, seq))
    seq += len(apply_trade_turn(world, 1, seq))
    seq += len(advance_construction(world, 1, seq))
    world, events = economy.apply_upkeep(world, 1, seq_start=seq)
    elapsed = time.perf_counter() - started
    assert events
    assert len(world.cell_state) == 1024
    assert elapsed < 5.0
