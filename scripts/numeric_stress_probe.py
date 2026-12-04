#!/usr/bin/env python3
"""数值压力预设的零 LLM 入口检查与运行预算报告。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.domain.civ import country_blockade_targets
from app.domain.models import Simulation
from app.domain.ruleset import load_ruleset_by_id
from app.domain.world import WorldState
from app.engine.hexwar import sync_hex_garrisons_from_ledger
from app.engine.trade import apply_trade_routes_turn
from app.scenarios.loader import load_scenario

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCENARIO = ROOT / "scenarios" / "numeric_stress_world.yaml"


def build_report(path: str | Path = DEFAULT_SCENARIO) -> dict:
    scenario = load_scenario(path).scenario
    sim = Simulation(
        id="numeric-stress-probe",
        scenario_id=scenario.scenario_id,
        max_turns=scenario.max_turns or 30,
        random_seed=scenario.random_seed,
    )
    world = WorldState.from_scenario(sim, scenario)
    sync_hex_garrisons_from_ledger(world)
    apply_trade_routes_turn(world, 1)
    blockade_targets, truncated = country_blockade_targets(world, "calidor", 20)
    ruleset = load_ruleset_by_id(world.ruleset_id)
    country_rows = []
    for cid, country in sorted(world.countries.items()):
        population = sum(
            int(state.population)
            for state in world.cell_state.values()
            if world.hex_grid[state.cell_key].controller_country_id == cid
        )
        country_rows.append({
            "country_id": cid,
            "treasury": country.treasury,
            "food_stock": country.food_stock,
            "stability": country.stability,
            "population": population,
            "mobilized": country.manpower_mobilized,
        })
    facilities = {
        facility.value: {
            "gold_cost": spec.gold_cost,
            "industry_cost": spec.industry_cost,
            "build_years": spec.build_years,
        }
        for facility, spec in sorted(ruleset.facilities.items(), key=lambda item: item[0].value)
    }
    report = {
        "scenario_id": scenario.scenario_id,
        "countries": len(world.countries),
        "turns": sim.max_turns,
        "base_llm_calls": len(world.countries) * sim.max_turns * 5,
        "extra_policy_calls": "0..countries × eligible shift turns",
        "ruleset_id": world.ruleset_id,
        "initial_wars": sorted(world.wars),
        "initial_fronts": sorted(world.fronts),
        "trade_routes": [
            {
                "route_id": route.route_id,
                "pair_key": route.pair_key,
                "path_length": len(route.path_cell_keys),
                "status": route.status.value,
            }
            for route in world.trade_routes
        ],
        "calidor_blockade_targets": [target.model_dump(mode="json") for target in blockade_targets],
        "blockade_targets_truncated": truncated,
        "countries_at_start": country_rows,
        "facility_prices": facilities,
        "policy_cooldown_years": [axis.get("cooldown_years") for axis in ruleset.policy.get("axes", [])] if isinstance(ruleset.policy, dict) else [],
    }
    assert report["countries"] == 4
    assert report["turns"] == 30
    assert report["base_llm_calls"] == 600
    assert report["ruleset_id"] == "classical"
    assert report["initial_wars"] and report["initial_fronts"]
    assert len(report["trade_routes"]) >= 3
    assert len(report["calidor_blockade_targets"]) >= 2
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    report = build_report(args.scenario)
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
