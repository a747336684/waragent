"""TurnOrchestrator + 真实 Agent 决策管线的集成回归（Step 12 补齐：修复
“DECISION 阶段从未接入真实 Agent”的缺口）。

仅依赖注入型 stub 传输（不开启真实网络），与 app.agents.llm_gateway 自带测试的 stub 写法保持一致。
"""
from __future__ import annotations

import json
import os
import tempfile

from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.domain.enums import AgentCallStatus, SimulationStatus
from app.engine.turn_orchestrator import TurnOrchestrator
from app.persistence.database import Database
from app.persistence.repositories import AgentCallRepo, CommandRepo, SnapshotRepo
from app.persistence.snapshots import load_world
from app.scenarios.loader import load_scenario, load_scenario_dict

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)

GOOD = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"


def _stub_transport_all_hold(calls):
    def _transport(method, url, headers, body, timeout):
        calls.append(json.loads(body))
        resp = {"choices": [{"message": {"content": GOOD}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 5, "total_tokens": 20}}
        return 200, {}, json.dumps(resp).encode("utf-8")
    return _transport


def _court_off_scenario():
    """默认世界已随第一步放量启用朝廷；本文件回归单一领袖决策管线，故显式关闭。"""
    raw = load_scenario(SCENARIO_PATH).scenario.model_dump(mode="json")
    raw["court_enabled"] = False
    raw.pop("courts", None)
    raw.pop("court_constants", None)
    return load_scenario_dict(raw)


def _bootstrap_with_gateway():
    tmp = tempfile.NamedTemporaryFile(prefix="waragent_orch_dec_", suffix=".sqlite", delete=False)
    tmp.close()
    db = Database(tmp.name)
    calls: list[dict] = []
    gw = LlmGateway(LlmConfig(), transport=_stub_transport_all_hold(calls))
    orch = TurnOrchestrator(db, gateway=gw)
    lr = _court_off_scenario()
    sim = orch.bootstrap(lr.scenario, random_seed=42, max_turns=5)
    return orch, db, sim, calls


def test_gateway_wired_produces_completed_agent_calls_and_llm_traffic():
    orch, db, sim, calls = _bootstrap_with_gateway()
    try:
        n_countries = None
        with db.transaction() as tx:
            snap = SnapshotRepo.load_latest(tx, sim.id)
        n_countries = len(load_world(snap.payload_json).countries)

        result = orch.advance(sim.id, expected_turn=0, idempotency_key="k-0")
        assert result.turn == 1
        assert result.phase_results["DECISION"] == n_countries

        with db.transaction() as tx:
            rows = tx.execute(
                "SELECT payload_json FROM agent_calls WHERE simulation_id=? AND turn=1",
                (sim.id,),
            ).fetchall()
        assert len(rows) == n_countries
        statuses = {json.loads(r["payload_json"])["status"] for r in rows}
        assert statuses == {AgentCallStatus.COMPLETED.value}

        with db.transaction() as tx:
            cmd_rows = tx.execute(
                "SELECT payload_json FROM commands WHERE simulation_id=? AND turn=1",
                (sim.id,),
            ).fetchall()
        degraded_flags = {json.loads(r["payload_json"])["degraded"] for r in cmd_rows}
        assert degraded_flags == {False}

        # 真正发生了 LLM 请求（每国 1 次 LEADER，无需 REPAIR）
        assert len(calls) == n_countries
    finally:
        db.close()


def test_gateway_none_still_degrades_all_to_hold_backward_compatible():
    tmp = tempfile.NamedTemporaryFile(prefix="waragent_orch_nogw_", suffix=".sqlite", delete=False)
    tmp.close()
    db = Database(tmp.name)
    orch = TurnOrchestrator(db)  # 无 gateway，与旧测试保持一致
    lr = _court_off_scenario()
    sim = orch.bootstrap(lr.scenario, random_seed=1, max_turns=3)
    try:
        result = orch.advance(sim.id, expected_turn=0, idempotency_key="k-0")
        with db.transaction() as tx:
            rows = tx.execute(
                "SELECT payload_json FROM agent_calls WHERE simulation_id=? AND turn=1",
                (sim.id,),
            ).fetchall()
        statuses = {json.loads(r["payload_json"])["status"] for r in rows}
        assert statuses == {AgentCallStatus.DEGRADED.value}
    finally:
        db.close()


def test_estimate_call_budget_reflects_gateway_presence():
    orch, db, sim, _calls = _bootstrap_with_gateway()
    try:
        est = orch.estimate_call_budget(sim.id)
        assert est["gateway_configured"] is True
        assert est["remaining_turns"] == 5
        assert est["min_calls_total"] == est["country_count"] * 5
    finally:
        db.close()

    tmp = tempfile.NamedTemporaryFile(prefix="waragent_orch_est_", suffix=".sqlite", delete=False)
    tmp.close()
    db2 = Database(tmp.name)
    orch2 = TurnOrchestrator(db2)
    lr = _court_off_scenario()
    sim2 = orch2.bootstrap(lr.scenario, random_seed=2, max_turns=4)
    try:
        est2 = orch2.estimate_call_budget(sim2.id)
        assert est2["gateway_configured"] is False
        assert est2["min_calls_total"] == 0
        assert est2["max_calls_total"] == 0
    finally:
        db2.close()
