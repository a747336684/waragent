"""50-回合压力测试（Step 12 阶段 2）。

使用确定性 stub 传输（不开网络），注入三类场景：
1. 大多数调用返回合法 HOLD 决策（保证世界状态可预测且稳定）。
2. 周期性返回一次无法解析的文本，触发修复重试且修复后成功。
3. 周期性抛出 LlmTimeout，触发单国 HOLD 降级，不影响其他国家/其他回合。

校验：50 回合均推进成功，65 张快照（0..50），最终快照无负数、归一化字段在 [0,1]，
无 economy.fiscal_crisis / economy.famine 事件（默认场景均衡自检，疑䀥 11.13），
并汇总 LLM 调用次数/token 统计。
"""
from __future__ import annotations

import json
import os
import tempfile

from app.agents.errors import LlmTimeout
from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.domain.enums import AgentCallStatus
from app.engine.turn_orchestrator import TurnOrchestrator
from app.persistence.database import Database
from app.persistence.repositories import SnapshotRepo
from app.persistence.snapshots import load_world
from app.scenarios.loader import load_scenario, load_scenario_dict

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)

GOOD = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"
BAD = "NO DECISION BLOCK HERE"

NUM_TURNS = 50


def _court_off_scenario():
    """默认世界已随第一步放量启用朝廷；50 回合压力测试回归单一领袖均衡自检，故显式关闭。"""
    raw = load_scenario(SCENARIO_PATH).scenario.model_dump(mode="json")
    raw["court_enabled"] = False
    raw.pop("courts", None)
    raw.pop("court_constants", None)
    return load_scenario_dict(raw)


def _make_stub_transport(stats):
    """确定性场景注入：每 7 次调用中第 1 次返回无法解析文本（修复后第二次回复合法），
    每 11 次中第 1 次超时（无修复机会，直接降级），其余正常。
    """

    def _transport(method, url, headers, body, timeout):
        stats["n_calls"] += 1
        n = stats["n_calls"]
        if n % 11 == 0:
            raise LlmTimeout("stub injected timeout")
        if n % 7 == 0 and n not in stats["already_repaired"]:
            stats["already_repaired"].add(n)
            resp = {"choices": [{"message": {"content": BAD}}]}
            return 200, {}, json.dumps(resp).encode("utf-8")
        resp = {
            "choices": [{"message": {"content": GOOD}}],
            "usage": {"prompt_tokens": 18, "completion_tokens": 6, "total_tokens": 24},
        }
        return 200, {}, json.dumps(resp).encode("utf-8")

    return _transport


def test_50_turn_stress_run_with_injected_repair_and_timeout():
    tmp = tempfile.NamedTemporaryFile(prefix="waragent_stress_", suffix=".sqlite", delete=False)
    tmp.close()
    db = Database(tmp.name)
    stats = {"n_calls": 0, "already_repaired": set()}
    gw = LlmGateway(LlmConfig(transport_retries=0), transport=_make_stub_transport(stats))
    orch = TurnOrchestrator(db, gateway=gw)
    lr = _court_off_scenario()
    sim = orch.bootstrap(lr.scenario, random_seed=7, max_turns=NUM_TURNS)
    try:
        completed = 0
        degraded = 0
        repaired = 0
        prompt_tokens_total = 0
        completion_tokens_total = 0
        for turn in range(NUM_TURNS):
            result = orch.advance(sim.id, expected_turn=turn, idempotency_key=f"stress-{turn}")
            assert result.turn == turn + 1
            with db.transaction() as tx:
                rows = tx.execute(
                    "SELECT payload_json FROM agent_calls WHERE simulation_id=? AND turn=?",
                    (sim.id, turn + 1),
                ).fetchall()
            for r in rows:
                payload = json.loads(r["payload_json"])
                if payload["status"] == AgentCallStatus.COMPLETED.value:
                    completed += 1
                elif payload["status"] == AgentCallStatus.DEGRADED.value:
                    degraded += 1
                if payload.get("repair_used"):
                    repaired += 1
                prompt_tokens_total += payload.get("prompt_tokens") or 0
                completion_tokens_total += payload.get("completion_tokens") or 0

        assert completed + degraded > 0
        assert degraded > 0, "应至少触发过一次超时降级"
        assert repaired > 0, "应至少触发过一次修复成功"

        with db.transaction() as tx:
            assert SnapshotRepo.count(tx, sim.id) == NUM_TURNS + 1
            snap = SnapshotRepo.load_latest(tx, sim.id)
            fiscal_rows = tx.execute(
                "SELECT COUNT(*) AS n FROM domain_events WHERE simulation_id=? AND type IN"
                " ('economy.fiscal_crisis','economy.famine')",
                (sim.id,),
            ).fetchone()

        world = load_world(snap.payload_json)
        assert world.simulation.current_turn == NUM_TURNS
        for c in world.countries.values():
            assert c.treasury >= 0
            assert c.food_stock >= 0
            assert c.manpower_available >= 0 and c.manpower_mobilized >= 0
            for name in (
                "industry", "stability", "war_exhaustion",
                "diplomatic_reputation", "military_quality",
                "readiness", "morale",
            ):
                v = getattr(c, name)
                assert 0.0 <= v <= 1.0, f"{c.id}.{name}={v}"

        incomes = [c.income_per_turn for c in world.countries.values()]
        if incomes and min(incomes) > 0:
            assert max(incomes) / min(incomes) <= 3.0 + 1e-6, (
                "默认场景收入差距应≤ 3x（规格 11.13）"
            )

        assert fiscal_rows["n"] == 0, "默认场景 50 回合内不应出现财政危机/饥荒"

        # ---- Commit 10 §D-99：court_enabled=false 时朝议约束表应为空 ----
        # 注：executed_commands 存放所有命令历史（包括非朝廷命令），不是朝议专属。
        # court_minutes 表才是朝议専属的审计记录。
        with db.transaction() as tx:
            cm_row = tx.execute(
                "SELECT COUNT(*) AS n FROM court_minutes WHERE simulation_id=?",
                (sim.id,),
            ).fetchone()
        assert cm_row["n"] == 0, (
            "court_enabled=false（默认场景）：court_minutes 应为 0，"
            f"实为 {cm_row['n']}"
        )

        print(
            "STRESS_STATS",
            {
                "llm_calls_total": stats["n_calls"],
                "agent_calls_completed": completed,
                "agent_calls_degraded": degraded,
                "agent_calls_repaired": repaired,
                "prompt_tokens_total": prompt_tokens_total,
                "completion_tokens_total": completion_tokens_total,
            },
        )
    finally:
        db.close()
