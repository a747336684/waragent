#!/usr/bin/env python3
"""B5 cross-seam release gate owned by Agent B.

The normal regression suite verifies implemented behavior. This gate checks the
cross-document acceptance seams that a green regression can otherwise miss,
including the D-215--D-219 frozen amendment. It never mutates production files.
"""
from __future__ import annotations

import argparse
import ast
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class GateCheck:
    id: str
    status: str
    owner: str
    summary: str
    evidence: dict[str, Any]


def _function_node(path: Path, name: str) -> tuple[ast.FunctionDef, str]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node, ast.get_source_segment(source, node) or ""
    raise RuntimeError(f"{path}: function {name!r} not found")


def _meaningful_statements(node: ast.FunctionDef) -> list[ast.stmt]:
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr):
        value = body[0].value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            body = body[1:]
    return body


def check_allocation_hook() -> GateCheck:
    path = ROOT / "backend/app/engine/civ_world_hooks.py"
    node, _ = _function_node(path, "apply_civ_allocation")
    body = _meaningful_statements(node)
    is_empty_return = (
        len(body) == 2
        and isinstance(body[0], ast.Delete)
        and isinstance(body[1], ast.Return)
        and isinstance(body[1].value, ast.List)
        and not body[1].value.elts
    )
    return GateCheck(
        id="X-B-2-ALLOCATION-HOOK",
        status="BLOCKED" if is_empty_return else "PASS",
        owner="Agent A",
        summary=(
            "apply_civ_allocation is still the frozen no-op stub"
            if is_empty_return
            else "apply_civ_allocation is no longer the no-op stub"
        ),
        evidence={"path": str(path.relative_to(ROOT)), "empty_stub": is_empty_return},
    )


def check_allocation_contract() -> GateCheck:
    path = ROOT / "backend/app/domain/execution.py"
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    fields: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ExecutionContext":
            fields = [
                stmt.target.id
                for stmt in node.body
                if isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
            ]
            break
    memo_fields = [name for name in fields if "memo" in name.lower()]
    ok = bool(memo_fields)
    return GateCheck(
        id="CONTRACT-ALLOCATION-MEMOS",
        status="PASS" if ok else "CONTRACT_CHANGE_REQUIRED",
        owner="Shared frozen contract / Agent A model owner",
        summary=(
            "ExecutionContext exposes a memo-bearing allocation input"
            if ok
            else "ExecutionContext cannot carry the four validated minister memos required by §5.4"
        ),
        evidence={
            "path": str(path.relative_to(ROOT)),
            "fields": fields,
            "memo_fields": memo_fields,
        },
    )


def check_fortification_consumer() -> GateCheck:
    path = ROOT / "backend/app/engine/hexwar.py"
    _node, segment = _function_node(path, "hex_fortification_factor")
    consumes_modifier = "FORTIFICATION" in segment and (
        "turn_modifiers" in segment or "resolve" in segment or "modifier" in segment.lower()
    )
    return GateCheck(
        id="X-B-3-FORTIFICATION-CONSUMER",
        status="PASS" if consumes_modifier else "BLOCKED",
        owner="Agent A",
        summary=(
            "hex fortification consumes the FORTIFICATION modifier seam"
            if consumes_modifier
            else "hex fortification still reads only Region.fortification_level"
        ),
        evidence={
            "path": str(path.relative_to(ROOT)),
            "mentions_fortification_modifier": consumes_modifier,
        },
    )


def check_research_focus_and_gold() -> GateCheck:
    hook_path = ROOT / "backend/app/engine/civ_court_hooks.py"
    hook_source = hook_path.read_text(encoding="utf-8")
    tech_path = ROOT / "scenarios/rulesets/classical/tech.yaml"
    tech_data = yaml.safe_load(tech_path.read_text(encoding="utf-8"))
    rate = tech_data.get("research_gold_per_point")
    focus_ok = "research_focus_tech" in hook_source and "current_focus" in hook_source
    gold_ok = (
        isinstance(rate, (int, float))
        and float(rate) > 0.0
        and "research_gold" in hook_source
        and "country.treasury" in hook_source
        and "math.ceil" in hook_source
    )
    ok = focus_ok and gold_ok
    return GateCheck(
        id="B5-RESEARCH-FOCUS-GOLD",
        status="PASS" if ok else "BLOCKED",
        owner="Merged A/B contract",
        summary=(
            "typed focus lands and research consumes calibrated gold"
            if ok
            else "research focus or gold consumption is not fully wired"
        ),
        evidence={
            "hook_path": str(hook_path.relative_to(ROOT)),
            "tech_path": str(tech_path.relative_to(ROOT)),
            "focus_wired": focus_ok,
            "gold_wired": gold_ok,
            "research_gold_per_point": rate,
        },
    )


def check_supply_consumer() -> GateCheck:
    path = ROOT / "backend/app/engine/hexwar.py"
    _node, segment = _function_node(path, "hex_front_supply_ratio")
    ok = "SUPPLY_RANGE" in segment and "supply_capacity" in segment
    return GateCheck(
        id="B5-SUPPLY-RANGE-CONSUMER",
        status="PASS" if ok else "BLOCKED",
        owner="Agent A",
        summary=(
            "hex supply capacity consumes SUPPLY_RANGE"
            if ok
            else "SUPPLY_RANGE is not connected to the existing supply input"
        ),
        evidence={"path": str(path.relative_to(ROOT)), "consumer_wired": ok},
    )


def check_mobilization_consumer() -> GateCheck:
    path = ROOT / "backend/app/engine/mobilization.py"
    source = path.read_text(encoding="utf-8")
    ok = (
        "ModifierKind.MOBILIZATION_CEILING" in source
        and "batch_wanted" in source
        and "turn_modifiers(world, turn)" in source
    )
    return GateCheck(
        id="B5-MOBILIZATION-CEILING-CONSUMER",
        status="PASS" if ok else "BLOCKED",
        owner="Agent A",
        summary=(
            "mobilization batch consumes MOBILIZATION_CEILING"
            if ok
            else "MOBILIZATION_CEILING does not affect the existing batch ceiling"
        ),
        evidence={"path": str(path.relative_to(ROOT)), "consumer_wired": ok},
    )


def _scenario_tenure(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    max_turns = int(data["max_turns"])
    monarch = int(
        data["court_constants"]["personnel"]["tenure_turns_by_seat"]["MONARCH"]
    )
    return {
        "path": str(path.relative_to(ROOT)),
        "max_turns": max_turns,
        "monarch_tenure": monarch,
        "one_reign_runtime_safe": monarch > max_turns,
    }


def check_release_scenarios() -> GateCheck:
    paths = (
        ROOT / "scenarios/default_world.yaml",
        ROOT / "backend/app/scenarios/default_world.yaml",
        ROOT / "scenarios/persona_ab_asteria_finance_stability.yaml",
        ROOT / "scenarios/persona_ab_asteria_finance_trade.yaml",
    )
    rows = [_scenario_tenure(path) for path in paths]
    ok = all(row["one_reign_runtime_safe"] for row in rows)
    return GateCheck(
        id="X-B-4-D209-RELEASE-DATA",
        status="PASS" if ok else "BLOCKED",
        owner="Agent A release scenarios / shared D-209 boundary",
        summary=(
            "all release scenarios keep one monarch past the full horizon"
            if ok
            else "release scenarios use equality, but personnel advances tenure before its >= replacement check"
        ),
        evidence={"scenarios": rows, "minimum_safe_value": "max_turns + 1"},
    )


def check_frontend_generated_scenarios() -> GateCheck:
    paths = sorted(
        (ROOT / "frontend/src/features/setup/hexPresetSnapshots").glob("hex_*.json")
    )
    rows: list[dict[str, Any]] = []
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        max_turns = int(data["max_turns"])
        monarch = int(
            data["court_constants"]["personnel"]["tenure_turns_by_seat"]["MONARCH"]
        )
        rows.append(
            {
                "path": str(path.relative_to(ROOT)),
                "max_turns": max_turns,
                "monarch_tenure": monarch,
                "one_reign_runtime_safe": monarch > max_turns,
            }
        )
    source = (ROOT / "frontend/src/features/setup/courtScenario.ts").read_text(
        encoding="utf-8"
    )
    dynamic = "MONARCH = maxTurns + 1" in source
    ok = bool(rows) and dynamic and all(row["one_reign_runtime_safe"] for row in rows)
    return GateCheck(
        id="B-D209-GENERATED-WORLDS",
        status="PASS" if ok else "FAIL",
        owner="Agent B",
        summary=(
            "generated worlds materialize a horizon-safe monarch tenure"
            if ok
            else "generated worlds can replace the monarch inside the requested horizon"
        ),
        evidence={"dynamic_horizon_override": dynamic, "snapshots": rows},
    )


def check_d215_reign_goal_result() -> GateCheck:
    paths = {
        "policy": ROOT / "backend/app/domain/legacy_policy.py",
        "civ": ROOT / "backend/app/domain/civ.py",
        "world": ROOT / "backend/app/domain/world.py",
        "scoring": ROOT / "backend/app/engine/scoring.py",
        "minutes": ROOT / "backend/app/engine/court_minutes.py",
        "projection": ROOT / "backend/app/api/_projections.py",
    }
    source = {key: path.read_text(encoding="utf-8") for key, path in paths.items()}
    evidence = {
        "neutral_result_model": "class ReignGoalResult" in source["civ"],
        "terminal_evaluator": "def evaluate_reign_goals" in source["policy"],
        "world_persistence": "reign_goal_results" in source["world"],
        "score_metadata_only": "reign_goal_fulfilled" in source["scoring"],
        "minute_bridge": "reign_goal_result_line" in source["minutes"],
        "visibility_projection": "reign_goal_results" in source["projection"],
    }
    ok = all(evidence.values())
    return GateCheck(
        id="D-215-REIGN-GOAL-RESULT",
        status="PASS" if ok else "BLOCKED",
        owner="Frozen amendment / merged A+B",
        summary=(
            "terminal reign goals persist a neutral result and reach score/minute projections"
            if ok else "terminal reign-goal result is not fully wired end to end"
        ),
        evidence=evidence,
    )


def check_d216_command_blockade() -> GateCheck:
    hexwar = (ROOT / "backend/app/engine/hexwar.py").read_text(encoding="utf-8")
    trade = (ROOT / "backend/app/engine/trade.py").read_text(encoding="utf-8")
    civ = (ROOT / "backend/app/domain/civ.py").read_text(encoding="utf-8")
    evidence = {
        "combat_command_consumer": "def apply_blockade_commands" in hexwar,
        "applied_event": "military.blockade_applied" in hexwar,
        "no_effect_event": "military.blockade_no_effect" in hexwar,
        "route_bound_mark": "route_id: str" in civ,
        "exact_previous_turn": 'getattr(mark, "turn", -1)) != int(turn) - 1' in trade,
        "route_recheck": 'getattr(mark, "route_id", "")) != route_id' in trade,
        "war_and_garrison_recheck": (
            "active_war_enemies" in trade and "adjacent_blockade_cell" in trade
        ),
    }
    ok = all(evidence.values())
    return GateCheck(
        id="D-216-COMMAND-BLOCKADE",
        status="PASS" if ok else "BLOCKED",
        owner="Frozen amendment / merged A+B",
        summary=(
            "BLOCKADE is command-driven, route-bound, T-1 fresh, and revalidated"
            if ok else "blockade still has an automatic or stale-marker seam"
        ),
        evidence=evidence,
    )


def check_d217_allocation_freshness() -> GateCheck:
    construction = (ROOT / "backend/app/engine/construction.py").read_text(
        encoding="utf-8"
    )
    research = (ROOT / "backend/app/engine/civ_court_hooks.py").read_text(
        encoding="utf-8"
    )
    exact = "int(alloc.turn) == int(turn) - 1"
    evidence = {
        "construction_exact_t_minus_1": exact in construction,
        "research_exact_t_minus_1": (
            "int(alloc.turn) != int(turn) - 1" in research
            and "if alloc is None" in research
        ),
    }
    ok = all(evidence.values())
    return GateCheck(
        id="D-217-ALLOCATION-FRESHNESS",
        status="PASS" if ok else "BLOCKED",
        owner="Frozen amendment / merged A+B",
        summary=(
            "construction and research consume only an exact T-1 allocation"
            if ok else "an allocation consumer still accepts missing/stale/same/future input"
        ),
        evidence=evidence,
    )


def check_d218_modifier_clamp_events() -> GateCheck:
    consumer_paths = (
        ROOT / "backend/app/domain/civ.py",
        ROOT / "backend/app/engine/construction.py",
        ROOT / "backend/app/engine/population.py",
        ROOT / "backend/app/engine/trade.py",
        ROOT / "backend/app/engine/mobilization.py",
        ROOT / "backend/app/engine/hexwar.py",
        ROOT / "backend/app/engine/civ_court_hooks.py",
    )
    consumers: dict[str, dict[str, bool]] = {}
    for path in consumer_paths:
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
        direct_resolve = any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "resolve"
            for node in ast.walk(tree)
        )
        consumers[str(path.relative_to(ROOT))] = {
            "uses_world_wrapper": "resolve_for_world" in text,
            "direct_resolve_absent": not direct_resolve,
        }
    modifiers = (ROOT / "backend/app/domain/modifiers.py").read_text(encoding="utf-8")
    world = (ROOT / "backend/app/domain/world.py").read_text(encoding="utf-8")
    projection = (ROOT / "backend/app/api/_projections.py").read_text(encoding="utf-8")
    evidence: dict[str, Any] = {
        "event_model": "class ModifierClampEvent" in modifiers,
        "full_sha256": "hexdigest()" in modifiers,
        "current_turn_clear": "prepare_modifier_clamp_events" in modifiers,
        "world_persistence": "modifier_clamp_events" in world,
        "visibility_projection": "modifier_clamp_events" in projection,
        "consumers": consumers,
    }
    ok = all(bool(evidence[key]) for key in (
        "event_model", "full_sha256", "current_turn_clear",
        "world_persistence", "visibility_projection",
    )) and all(all(row.values()) for row in consumers.values())
    return GateCheck(
        id="D-218-MODIFIER-CLAMP-EVENT",
        status="PASS" if ok else "BLOCKED",
        owner="Frozen amendment / merged A+B",
        summary=(
            "all modifier consumers emit deduplicated current-turn clamp audit records"
            if ok else "modifier clamping bypasses the structured current-turn audit seam"
        ),
        evidence=evidence,
    )


def check_d219_structured_promises() -> GateCheck:
    ledger = (ROOT / "backend/app/domain/relations_ledger.py").read_text(
        encoding="utf-8"
    )
    accept_segment = _function_node(
        ROOT / "backend/app/engine/diplomacy.py", "_do_accept"
    )[1]
    aftermath = (ROOT / "backend/app/engine/civ_court_hooks.py").read_text(
        encoding="utf-8"
    )
    evidence = {
        "typed_terms": "class PromiseTerms" in ledger,
        "strict_normalizer": "def normalize_proposal_terms" in ledger,
        "deterministic_entry_id": "def derive_proposal_promise_entry_id" in ledger,
        "accept_transition_opens": "open_promise_from_accepted_proposal" in accept_segment,
        "opened_event": "diplomacy.promise_opened" in accept_segment,
        "mechanical_fulfillment": "def mark_fulfilled_promises" in ledger,
        "aftermath_before_settlement": (
            "mark_fulfilled_promises(world, int(turn))" in aftermath
            and "settle_due_promises(world, int(turn), rules)" in aftermath
            and aftermath.index("mark_fulfilled_promises(world, int(turn))")
            < aftermath.index("settle_due_promises(world, int(turn), rules)")
        ),
        "no_content_inference": "proposal.content" not in ledger,
    }
    ok = all(evidence.values())
    return GateCheck(
        id="D-219-STRUCTURED-PROMISES",
        status="PASS" if ok else "BLOCKED",
        owner="Frozen amendment / merged A+B",
        summary=(
            "accepted typed promise terms open and settle one deterministic ledger entry"
            if ok else "promise creation or fulfillment still lacks the structured transition seam"
        ),
        evidence=evidence,
    )


def build_report() -> dict[str, Any]:
    checks = [
        check_allocation_hook(),
        check_allocation_contract(),
        check_research_focus_and_gold(),
        check_fortification_consumer(),
        check_supply_consumer(),
        check_mobilization_consumer(),
        check_release_scenarios(),
        check_frontend_generated_scenarios(),
        check_d215_reign_goal_result(),
        check_d216_command_blockade(),
        check_d217_allocation_freshness(),
        check_d218_modifier_clamp_events(),
        check_d219_structured_promises(),
    ]
    blockers = [check for check in checks if check.status != "PASS"]
    return {
        "gate": "B5 cross-seam release gate",
        "verdict": "GO" if not blockers else "NO-GO",
        "checks": [asdict(check) for check in checks],
        "blocking_ids": [check.id for check in blockers],
        "agent_b_owned_checks_pass": all(
            check.status == "PASS" for check in checks if check.owner == "Agent B"
        ),
    }


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# B5 Cross-Seam Release Gate",
        "",
        "> Generated by `scripts/court_b5_release_gate.py`; do not hand-edit measured status.",
        "",
        f"**Verdict: {report['verdict']}**",
        "",
        "| Gate | Status | Owner | Summary |",
        "|---|---|---|---|",
    ]
    for check in report["checks"]:
        lines.append(
            f"| `{check['id']}` | **{check['status']}** | {check['owner']} | {check['summary']} |"
        )
    lines.extend(
        [
            "",
            "The gate is intentionally independent of the green regression suite: a no-op",
            "hook, a missing cross-layer input, or a consumer seam can remain unexercised by",
            "unit tests. Agent B must not repair A-owned files or invent a second data channel.",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument(
        "--allow-no-go",
        action="store_true",
        help="write the diagnostic report but return zero for packaging",
    )
    args = parser.parse_args(argv)
    report = build_report()
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(payload, encoding="utf-8")
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(markdown(report), encoding="utf-8")
    print(payload, end="")
    if report["verdict"] == "GO" or args.allow_no_go:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
