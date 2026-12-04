"""官方命令/实际命令分离的编排器集成回归（施工步骤 6 / §9.4）。

验收口径（DoD）：
1. ``court_enabled=false`` 时结果与基线一致，且零偏移；
2. 同种子重放字节一致；
3. 无适用命令时不凭空造动作。
"""
from __future__ import annotations

import json
import os
import tempfile

from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.engine.turn_orchestrator import TurnOrchestrator
from app.persistence.database import Database
from app.persistence.repositories import ExecutedCommandRepo, SnapshotRepo
from app.scenarios.loader import load_scenario

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)
GOOD = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"


def _transport(method, url, headers, body, timeout):
    resp = {
        "choices": [{"message": {"content": GOOD}}],
        "usage": {
            "prompt_tokens": 15, "completion_tokens": 5, "total_tokens": 20,
        },
    }
    return 200, {}, json.dumps(resp).encode("utf-8")


def _run_one_turn(seed: int = 42):
    """跑完整一回合，返回（快照 JSON, 实际命令列表）。"""
    tmp = tempfile.NamedTemporaryFile(
        prefix="waragent_eff_", suffix=".sqlite", delete=False,
    )
    tmp.close()
    db = Database(tmp.name)
    orch = TurnOrchestrator(db, gateway=LlmGateway(LlmConfig(), transport=_transport))
    lr = load_scenario(SCENARIO_PATH)
    sim = orch.bootstrap(lr.scenario, random_seed=seed, max_turns=5)
    orch.advance(sim.id, expected_turn=0, idempotency_key="k-0")
    with db.transaction() as tx:
        snap = SnapshotRepo.load_latest(tx, sim.id)
        contexts = ExecutedCommandRepo.list_by_turn(tx, sim.id, 1)
    return snap.payload_json, contexts


def test_executed_commands_persist_one_context_per_country():
    """实际命令与官方命令分开落盘，每国一条。"""
    _, contexts = _run_one_turn()
    assert contexts, "executed_commands 表不应为空"
    ids = [c.effective_command.country_id for c in contexts]
    assert len(ids) == len(set(ids))


def test_court_disabled_run_has_zero_deviations():
    """§15：court_enabled=false 时不得出现任何阳奉阴违。"""
    _, contexts = _run_one_turn()
    for ctx in contexts:
        assert ctx.deviations == ()
        assert ctx.deferred_domestic_effects == ()
        assert ctx.diplomatic_delivery == {}


def test_no_applicable_command_invents_no_action():
    """全员 HOLD 时，实际命令不得凭空多出动作。"""
    _, contexts = _run_one_turn()
    for ctx in contexts:
        assert len(ctx.effective_command.military) == 1
        assert ctx.effective_command.military[0].action.value == "HOLD"
        assert ctx.effective_command.diplomatic == []


def test_resource_envelope_is_populated_from_real_stock():
    """预算信封必须来自真实存量，不是占位 0。"""
    _, contexts = _run_one_turn()
    assert any(c.resource_envelope.gold_available > 0.0 for c in contexts)
    for ctx in contexts:
        env = ctx.resource_envelope
        assert env.gold_allocated <= env.gold_available
        assert env.manpower_allocated <= env.manpower_available


def _normalize_snapshot(snapshot_json: str) -> str:
    """剥掉与种子无关的身份字段（新建存档的 UUID 与建档时刻）。

    两次 bootstrap 必然得到不同的 ``simulation.id`` 与 ``created_at``，
    这两项与随机种子无关；其余字段一个字节都不允许变。
    """
    payload = json.loads(snapshot_json)
    sim = payload.get("simulation")
    if isinstance(sim, dict):
        sim["id"] = "<sim>"
        sim["created_at"] = "<ts>"
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def _normalize_context(ctx) -> str:
    """同理：每次跑都新生成 agent call UUID，比对前归一。"""
    data = json.loads(ctx.model_dump_json())
    data["official_command_id"] = "<cmd>"
    cmd = data.get("effective_command")
    if isinstance(cmd, dict):
        cmd["source_agent_call_id"] = "<cmd>"
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def test_same_seed_replays_byte_identical():
    """DoD：同种子重放，快照与实际命令均逐字节一致。"""
    snap_a, ctx_a = _run_one_turn(seed=42)
    snap_b, ctx_b = _run_one_turn(seed=42)
    assert _normalize_snapshot(snap_a) == _normalize_snapshot(snap_b)
    assert [_normalize_context(c) for c in ctx_a] == [
        _normalize_context(c) for c in ctx_b
    ]
