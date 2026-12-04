#!/usr/bin/env python3
"""4 国 × 30 回合五席真实管线探针（确定性长字段模型替身）。

与 ``numeric_stress_probe.py`` 的静态入口检查不同，本脚本会创建真实 SQLite
模拟并完整经过三波朝议、提示渲染、解析、验证、命令冻结、全部结算阶段与快照。
替身故意把四臣叙述字段写到契约上限附近；这正是 2026-08-27 生产日志里 T2
开始触发旧 6000-token 硬墙、而旧的“短 HOLD”50 回合测试没有覆盖的形状。
D-230 回归要求这些长字段与原始 LEGAL_ACTIONS 排版逐字保留，并由 10000-token
君主硬预算直接承载，不得依赖任何新增压缩或改写。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

# 允许按文档从仓库根目录直接执行 ``python3 scripts/...``，不依赖调用者预设
# PYTHONPATH；测试运行器仍可照常导入本模块。
ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.agents.prompt_builder import TOTAL_BUDGET
from app.agents.tokens import estimate_tokens
from app.domain.events import AgentCall
from app.engine.turn_orchestrator import TurnOrchestrator
from app.persistence.database import Database
from app.persistence.repositories import SnapshotRepo
from app.persistence.snapshots import load_world
from app.scenarios.loader import load_scenario

DEFAULT_SCENARIO = ROOT / "scenarios" / "numeric_stress_world.yaml"
TOTAL_PROMPT_BUDGET = TOTAL_BUDGET
SEATS_PER_COUNTRY = 5

_NARRATIVE = "国家长远利益与当前风险必须同时衡量"


def _fill(limit: int) -> str:
    """确定性生成恰好 ``limit`` 个字符的合法叙述。"""
    return (_NARRATIVE * (limit // len(_NARRATIVE) + 1))[:limit]


def _common_memo(seat: str, body: str) -> str:
    return (
        "<MEMO>\n"
        f"SEAT: {seat}\n"
        f"STANCE: {_fill(40)}\n"
        f"ASSESSMENT: {_fill(120)}\n"
        f"{body}\n"
        "URGENCY: 5\n"
        f"RISK_IF_IGNORED: {_fill(80)}\n"
        f"TO_MONARCH: {_fill(120)}\n"
        "</MEMO>"
    )


def _reply_for_prompt(prompt: str) -> str:
    """按席位回放字段完整、机器值保守、叙述接近上限的合法答复。"""
    # 先认固定 SEAT；大臣提示也会引用旧君主协议中的 DECISION 字样，不能反过来判。
    if "SEAT: FINANCE_MINISTER" in prompt:
        return _common_memo(
            "FINANCE_MINISTER",
            "BUDGET_CEILING: gold=0 | manpower=0 | food=0\n"
            "DEFICIT_FORECAST: turns=NONE | verdict=SOLVENT\n"
            "CUT_RECOMMENDATION: seat=NONE | gold=0 | reason=NONE\n"
            f"REVENUE_NOTE: {_fill(80)}",
        )
    if "SEAT: INTERIOR_MINISTER" in prompt:
        return _common_memo(
            "INTERIOR_MINISTER",
            "MOBILIZATION_LIMIT: manpower=0 | stability_cost=0.00\n"
            "STABILITY_FORECAST: turns=NONE | verdict=STABLE\n"
            "FACTION_MOOD: NONE\n"
            f"LONG_TERM_NOTE: {_fill(80)}\n"
            "BUDGET_REQUEST: gold_works=0 | gold_research=0\n"
            "PROPOSED_WORKS: NONE\n"
            "RESEARCH_FOCUS: tech=NONE | share=0",
        )
    if "SEAT: WAR_MINISTER" in prompt:
        return _common_memo(
            "WAR_MINISTER",
            "PROPOSED_ACTION_1: HOLD\n"
            "TARGET_1: NONE\n"
            "PARAMETERS_1: commitment=NONE\n"
            "PROPOSED_ACTION_2: NONE\n"
            "TARGET_2: NONE\n"
            "PARAMETERS_2: NONE\n"
            "PROPOSED_ACTION_3: NONE\n"
            "TARGET_3: NONE\n"
            "PARAMETERS_3: NONE\n"
            "BUDGET_REQUEST: gold=0 | manpower=AUTO",
        )
    if "SEAT: FOREIGN_MINISTER" in prompt:
        return _common_memo(
            "FOREIGN_MINISTER",
            "THREAT_RANKING: NONE\n"
            "PROPOSED_DIPLOMATIC_1: NONE\n"
            "PROPOSED_DIPLOMATIC_2: NONE\n"
            f"REPUTATION_COST: {_fill(60)}\n"
            "BUDGET_REQUEST: gold=0",
        )

    # 君主仍走完整正式解析/验证；选择 HOLD 可让 30 回合结果确定性、同时把测试
    # 聚焦在长上下文与全阶段事务，而不是某一套战略脚本。
    return (
        "<DECISION>\n"
        "MAIN_ACTION_1: HOLD\n"
        "TARGET_1: NONE\n"
        "PARAMETERS_1: commitment=NONE\n"
        "MAIN_ACTION_2: NONE\n"
        "TARGET_2: NONE\n"
        "PARAMETERS_2: NONE\n"
        "MAIN_ACTION_3: NONE\n"
        "TARGET_3: NONE\n"
        "PARAMETERS_3: NONE\n"
        "DIPLOMATIC_ACTION_1: NONE\n"
        "DIPLOMATIC_ACTION_2: NONE\n"
        "PUBLIC_MESSAGE: NONE\n"
        "WAR_MINISTER: REJECTED\n"
        "FINANCE_MINISTER: ADOPTED\n"
        "FOREIGN_MINISTER: REJECTED\n"
        "INTERIOR_MINISTER: ADOPTED\n"
        "RULING_REASON: 四席建议均已审阅，本回合不增兵不举债，先守存量并观察局势。\n"
        "</DECISION>"
    )


class _LongMemoTransport:
    """OpenAI Chat Completions 兼容的确定性内存传输。"""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(
        self, method: str, url: str, headers: dict, body: bytes, timeout: float
    ) -> tuple[int, dict, bytes]:
        payload = json.loads(body.decode("utf-8"))
        prompt = "\n".join(str(message["content"]) for message in payload["messages"])
        reply = _reply_for_prompt(prompt)
        self.calls += 1
        response = {"choices": [{"message": {"content": reply}}]}
        return 200, {}, json.dumps(response, ensure_ascii=False).encode("utf-8")


def _state_digest(snapshot_json: str) -> str:
    """只哈希会影响玩法的确定性终局字段，排除模拟 UUID/时间戳。"""
    world = load_world(snapshot_json)
    canonical: dict[str, Any] = {
        "turn": world.simulation.current_turn,
        "countries": {
            cid: {
                "treasury": country.treasury,
                "food": country.food_stock,
                "stability": country.stability,
                "available": country.manpower_available,
                "mobilized": country.manpower_mobilized,
                "readiness": country.readiness,
                "morale": country.morale,
            }
            for cid, country in sorted(world.countries.items())
        },
        "regions": {
            rid: {
                "controller": region.controller_country_id,
                "fort": region.fortification_level,
                "infrastructure": region.infrastructure,
            }
            for rid, region in sorted(world.regions.items())
        },
        "wars": {
            wid: war.model_dump(mode="json")
            for wid, war in sorted(world.wars.items())
        },
        "fronts": {
            fid: front.model_dump(mode="json")
            for fid, front in sorted(world.fronts.items())
        },
        "cell_state": {
            key: state.model_dump(mode="json")
            for key, state in sorted(world.cell_state.items())
        },
    }
    blob = json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def run_once(
    scenario_path: str | Path = DEFAULT_SCENARIO,
    *,
    turns: int = 30,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """完整推进一次并执行硬断言；任一回合失败会直接非零退出。"""
    scenario = load_scenario(scenario_path).scenario
    if len(scenario.countries) != 4:
        raise AssertionError(f"runtime probe requires 4 countries, got {len(scenario.countries)}")
    if turns != 30:
        raise AssertionError(f"release runtime probe is frozen at 30 turns, got {turns}")

    cleanup = db_path is None
    if db_path is None:
        fd, temp_name = tempfile.mkstemp(prefix="numeric-stress-runtime-", suffix=".sqlite")
        os.close(fd)
        db_path = temp_name
    db_path = str(db_path)
    db = Database(db_path)
    transport = _LongMemoTransport()
    gateway = LlmGateway(
        LlmConfig(transport_retries=0),
        transport=transport,
        global_concurrency=8,
        per_country_concurrency=2,
    )
    orchestrator = TurnOrchestrator(db, gateway=gateway)
    simulation = orchestrator.bootstrap(
        scenario,
        random_seed=scenario.random_seed,
        max_turns=turns,
    )
    try:
        turn_stats: list[dict[str, int]] = []
        for expected_turn in range(turns):
            result = orchestrator.advance(
                simulation.id,
                expected_turn=expected_turn,
                idempotency_key=f"runtime-probe-{expected_turn + 1}",
            )
            if result.turn != expected_turn + 1:
                raise AssertionError(
                    f"turn mismatch: expected {expected_turn + 1}, got {result.turn}"
                )
            turn_stats.append(
                {
                    "turn": result.turn,
                    "court_calls_ok": result.court_calls_ok,
                    "court_calls_sick": result.court_calls_sick,
                    "court_repairs": result.court_repairs,
                    "events": result.events_count,
                }
            )

        with db.transaction() as tx:
            rows = tx.execute(
                "SELECT payload_json FROM agent_calls WHERE simulation_id=? "
                "ORDER BY turn, country_id, seat",
                (simulation.id,),
            ).fetchall()
            calls = [AgentCall.model_validate_json(row["payload_json"]) for row in rows]
            final_snapshot = SnapshotRepo.load_latest(tx, simulation.id)
            snapshot_count = SnapshotRepo.count(tx, simulation.id)

        assert final_snapshot is not None
        expected_records = len(scenario.countries) * turns * SEATS_PER_COUNTRY
        problems = [
            call
            for call in calls
            if call.status.value != "COMPLETED"
            or call.parse_errors
            or call.validation_code
            or call.repair_used
        ]
        monarch_calls = [call for call in calls if getattr(call.seat, "value", "") == "MONARCH"]
        internal_prompt_tokens = [estimate_tokens(call.prompt_user) for call in monarch_calls]
        original_legal_layout = sum(
            "主军事动作（每回合可选 1~3 个" in call.prompt_user
            and "同目标动作合并展示" not in call.prompt_user
            for call in monarch_calls
        )
        required_court_lines = (
            "主张：" + _fill(40),
            "判断：" + _fill(120),
            "若不采纳：" + _fill(80),
            "呈君之言：" + _fill(120),
        )
        complete_court_memos = sum(
            "[COURT_MEMOS]" in call.prompt_user
            and all(call.prompt_user.count(line) >= 4 for line in required_court_lines)
            for call in monarch_calls
        )

        assert final_snapshot.turn == turns
        assert snapshot_count == turns + 1
        assert len(calls) == expected_records
        assert transport.calls == expected_records
        assert not problems, [
            (c.turn, c.country_id, getattr(c.seat, "value", None), c.validation_code, c.parse_errors)
            for c in problems[:10]
        ]
        assert len(monarch_calls) == len(scenario.countries) * turns
        assert TOTAL_PROMPT_BUDGET == 10_000
        assert max(internal_prompt_tokens) <= TOTAL_PROMPT_BUDGET
        assert original_legal_layout == len(monarch_calls), (
            "at least one monarch prompt rewrote the original LEGAL_ACTIONS layout"
        )
        assert complete_court_memos == len(monarch_calls), (
            "at least one monarch prompt shortened a court narrative field"
        )

        return {
            "scenario_id": scenario.scenario_id,
            "countries": len(scenario.countries),
            "turns_completed": final_snapshot.turn,
            "snapshots": snapshot_count,
            "logical_seat_records": len(calls),
            "network_calls": transport.calls,
            "problem_calls": len(problems),
            "prompt_budget_errors": sum(
                "PROMPT_BUDGET_EXCEEDED" in error
                for call in calls
                for error in call.parse_errors
            ),
            "insufficient_resource_errors": sum(
                "INSUFFICIENT_RESOURCES" in error
                for call in calls
                for error in call.parse_errors
            ),
            "max_monarch_prompt_tokens_internal": max(internal_prompt_tokens),
            "original_legal_layout_prompts": original_legal_layout,
            "complete_court_memo_prompts": complete_court_memos,
            "state_digest_sha256": _state_digest(final_snapshot.payload_json),
            "per_turn": turn_stats,
            "db_path": db_path if not cleanup else None,
        }
    finally:
        db.close()
        if cleanup:
            try:
                os.remove(db_path)
            except FileNotFoundError:
                pass


def run_probe(
    scenario_path: str | Path = DEFAULT_SCENARIO, *, runs: int = 1
) -> dict[str, Any]:
    if runs < 1:
        raise ValueError("runs must be >= 1")
    results = [run_once(scenario_path) for _ in range(runs)]
    digests = {result["state_digest_sha256"] for result in results}
    if len(digests) != 1:
        raise AssertionError(f"state drift across {runs} runs: {sorted(digests)}")
    return {
        "status": "PASS",
        "runs": runs,
        "deterministic": len(digests) == 1,
        "result": results[0],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    report = run_probe(args.scenario, runs=args.runs)
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
