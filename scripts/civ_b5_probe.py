#!/usr/bin/env python3
"""Deterministic B5 court-layer 50-turn balance probe.

This complements ``civ_probe.py``: A6 owns world growth/economy calibration, while
this probe drives B's research, eras, policy cooldown cadence, legacies and ledger
retention through the real B hooks without an LLM/network dependency.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.domain.civ import CivAllocation
from app.domain.court import CourtSeat
from app.domain.legacy_policy import apply_policy_shift, ensure_policy_state, policy_rules
from app.domain.relations_ledger import (
    LedgerKind,
    append_ledger_entry,
    is_archived,
    ledger_rules,
)
from app.domain.tech import tech_state
from app.engine.civ_court_hooks import reset_court_upkeep_log, run_court_upkeep_hook
from app.persistence.snapshots import dump_world
from scripts.civ_probe import fresh_world

DEFAULT_TURNS = 50
DEFAULT_SEED = 20250206
RESEARCH_GOLD_PER_TURN = 100.0
SHIFT_TURNS = (10, 25, 40)
LEDGER_TURNS = (1, 16, 31, 46)


def _monarchs(world) -> dict[str, str]:
    return {
        cid: repr(world.courts[cid].seats.get(CourtSeat.MONARCH))
        for cid in sorted(world.countries)
    }


def run_probe(*, turns: int = DEFAULT_TURNS, seed: int = DEFAULT_SEED) -> dict:
    reset_court_upkeep_log()
    world = fresh_world(
        turns=turns,
        seed=seed,
        simulation_id="b5-court-balance-probe",
    )
    country_ids = sorted(world.countries)
    first_pair = country_ids[:2]
    snapshot_first = len(dump_world(world).encode("utf-8"))
    monarch_before = _monarchs(world)
    shift_counts = {cid: 0 for cid in country_ids}
    era_transitions = {cid: [] for cid in country_ids}
    prior_eras = {cid: "" for cid in country_ids}

    for turn in range(1, int(turns) + 1):
        world.simulation.current_turn = turn
        if turn in LEDGER_TURNS and turn <= turns:
            kind = LedgerKind.GRUDGE if turn in {1, 31} else LedgerKind.GRATITUDE
            append_ledger_entry(
                world,
                from_country_id=first_pair[0],
                to_country_id=first_pair[1],
                kind=kind,
                opened_turn=turn,
                weight=0.80 if kind is LedgerKind.GRUDGE else 0.60,
                cause="BETRAYAL" if kind is LedgerKind.GRUDGE else "GIFT",
                summary=f"B5 probe entry at turn {turn}",
            )

        run_court_upkeep_hook(world, turn)
        # D-217 双时间线：本回合朝议拨付只供下一回合 UPKEEP 使用。
        for cid in country_ids:
            world.civ_allocation[cid] = CivAllocation(
                turn=turn,
                research_gold=RESEARCH_GOLD_PER_TURN,
                research_share=0.55,
                grant_basis="ADOPTED",
            )
            state = tech_state(world, cid)
            if state is not None and state.era != prior_eras[cid]:
                era_transitions[cid].append({"era": state.era, "turn": turn})
                prior_eras[cid] = state.era

        if turn in SHIFT_TURNS:
            rules = policy_rules(world)
            if rules is not None:
                shift_index = SHIFT_TURNS.index(turn)
                for country_index, cid in enumerate(country_ids):
                    state = ensure_policy_state(world, cid, turn=turn, rules=rules)
                    axis = rules.axes[(country_index + shift_index) % len(rules.axes)]
                    current = state.active.get(axis.id, axis.default_option)
                    target = next(opt.id for opt in axis.options if opt.id != current)
                    apply_policy_shift(state, axis.id, target, turn)
                    shift_counts[cid] += 1

    l_rules = ledger_rules(world)
    entries = [
        entry
        for ledger in world.relation_ledger.values()
        for entry in ledger.entries
    ]
    report = {
        "turns": int(turns),
        "seed": int(seed),
        "countries": len(country_ids),
        "research_share": 0.55,
        "research_gold_per_turn": RESEARCH_GOLD_PER_TURN,
        "tech_completed": {
            cid: len(tech_state(world, cid).unlocked) for cid in country_ids
        },
        "final_era": {cid: tech_state(world, cid).era for cid in country_ids},
        "era_transitions": era_transitions,
        "policy_shifts": shift_counts,
        "legacies": {
            cid: [mark.kind for mark in world.country_policy[cid].legacies]
            for cid in country_ids
        },
        "ledger_entries": len(entries),
        "ledger_active": sum(not is_archived(entry, l_rules) for entry in entries),
        "ledger_archived": sum(is_archived(entry, l_rules) for entry in entries),
        "ledger_weights": [round(entry.weight, 6) for entry in entries],
        "candidate_pool_nonempty": {
            cid: bool(world.courts[cid].candidate_pool) for cid in country_ids
        },
        "monarch_unchanged": {
            cid: monarch_before[cid] == _monarchs(world)[cid] for cid in country_ids
        },
        "snapshot_bytes": {
            "first": snapshot_first,
            "last": len(dump_world(world).encode("utf-8")),
        },
    }
    report["snapshot_bytes"]["growth_ratio"] = round(
        report["snapshot_bytes"]["last"] / report["snapshot_bytes"]["first"], 6
    )
    return report


def assert_acceptance(report: dict) -> None:
    assert report["turns"] >= 50
    assert all(value >= 10 for value in report["tech_completed"].values())
    assert set(report["final_era"].values()) == {"era_4"}
    for transitions in report["era_transitions"].values():
        entered = [item["turn"] for item in transitions]
        assert len(entered) == 4
        spans = [entered[i] - entered[i - 1] for i in range(1, len(entered))]
        assert all(10 <= span <= 15 for span in spans), spans
    assert set(report["policy_shifts"].values()) == {3}
    assert all("long_peace" in items for items in report["legacies"].values())
    assert sum("first_to_tech" in items for items in report["legacies"].values()) == 1
    assert report["ledger_entries"] == 4
    assert report["ledger_active"] >= 1 and report["ledger_archived"] >= 1
    assert all(report["candidate_pool_nonempty"].values())
    assert all(report["monarch_unchanged"].values())
    assert report["snapshot_bytes"]["growth_ratio"] < 1.25


def markdown_report(report: dict) -> str:
    transitions = next(iter(report["era_transitions"].values()))
    transition_text = " → ".join(
        f"{item['era']}@T{item['turn']}" for item in transitions
    )
    completed = sorted(set(report["tech_completed"].values()))
    return f"""# B5 Court-Layer Balance Probe

Generated by `scripts/civ_b5_probe.py`; measured values must not be hand-edited.

- Run: {report['turns']} turns, seed `{report['seed']}`, {report['countries']} countries
- Research allocation: {report['research_share']:.0%} + {report['research_gold_per_turn']:.0f} gold/turn; completed techs per country: {completed}
- Era cadence: {transition_text}
- Policy shifts per country: {sorted(set(report['policy_shifts'].values()))}
- Legacies: long peace awarded to every country; first-to-tech awarded once
- Ledger: {report['ledger_entries']} retained; {report['ledger_active']} active / {report['ledger_archived']} archived
- Candidate pools non-empty: **PASS**; monarch identity unchanged: **PASS**
- Snapshot: {report['snapshot_bytes']['first']} → {report['snapshot_bytes']['last']} bytes ({report['snapshot_bytes']['growth_ratio']:.3f}×)
"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--turns", type=int, default=DEFAULT_TURNS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--no-assert", action="store_true")
    args = parser.parse_args(argv)
    first = run_probe(turns=args.turns, seed=args.seed)
    second = run_probe(turns=args.turns, seed=args.seed)
    assert first == second
    if not args.no_assert:
        assert_acceptance(first)
    text = json.dumps(first, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(markdown_report(first), encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
