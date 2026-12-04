"""Defect-Z 回归：SSE 事件必须真正被发布（施工文档 §11.28 / 步骤 9）。

背景：`SSEBroadcaster.publish()` 曾在全项目零调用站点，`GET /stream` 只能发出
`: connected` 与 `: ping` 保活注释，§11.28 定义的全部事件类型（turn.started /
turn.phase_changed / agent.status_changed / battle.resolved / event.created /
turn.completed / simulation.failed）永远无法产生。本文件锁定修复后的行为。

同时覆盖 `_sse.py` 的两个具体缺陷：
- `_turn_log.append` 曾在 `_lock` 之外执行，与 `flush_turn_log` 的
  "拷贝后重置" 交错时会静默丢事件；
- `flush_turn_log` 的读-重置非原子。
"""
from __future__ import annotations

import os
import tempfile
import threading

import pytest

from app.api._sse import SSEBroadcaster
from app.domain.enums import TurnPhase
from app.engine import economy as economy_module
from app.engine.errors import TurnTransactionError
from app.engine.turn_orchestrator import TurnOrchestrator
from app.persistence.database import Database
from app.scenarios.loader import load_scenario, load_scenario_dict


SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios",
    "default_world.yaml",
)

# §11.28 载荷字段契约（均为必填）。
_REQUIRED_FIELDS = {
    "turn.started": {"simulation_id", "turn", "status"},
    "turn.completed": {"simulation_id", "turn", "status"},
    "turn.phase_changed": {"simulation_id", "turn", "phase", "phase_index"},
    "agent.status_changed": {
        "simulation_id", "turn", "country_id", "status", "repair_used", "degraded",
    },
    "battle.resolved": {
        "battle_id", "turn", "front_id", "target_region_id", "outcome",
        "control_changed",
    },
    "event.created": {
        "event_id", "turn", "domain", "type", "actor_country_ids", "description",
    },
    "simulation.failed": {"simulation_id", "turn", "error_code", "message"},
}


class _Capture:
    """捕获发布器（测试替身，非生产代码）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def __call__(self, sim_id: str, event_type: str, payload: dict) -> None:
        self.calls.append((sim_id, event_type, payload))

    def types(self) -> list[str]:
        return [t for _, t, _ in self.calls]

    def of(self, event_type: str) -> list[dict]:
        return [p for _, t, p in self.calls if t == event_type]


def _court_off_scenario():
    """默认世界已随第一步放量启用朝廷；SSE 基线回归单一领袖路径，故显式关闭。"""
    raw = load_scenario(SCENARIO_PATH).scenario.model_dump(mode="json")
    raw["court_enabled"] = False
    raw.pop("courts", None)
    raw.pop("court_constants", None)
    return load_scenario_dict(raw)


def _bootstrap(publisher=None, max_turns=3, seed=42):
    tmp = tempfile.NamedTemporaryFile(
        prefix="waragent_sse_", suffix=".sqlite", delete=False
    )
    tmp.close()
    db = Database(tmp.name)
    orch = TurnOrchestrator(db, publisher=publisher)
    lr = _court_off_scenario()
    sim = orch.bootstrap(lr.scenario, random_seed=seed, max_turns=max_turns)
    return orch, db, sim


# ------------------------------------------------------------------ core wiring
def test_advance_publishes_events_at_all():
    """Defect-Z 核心：advance() 必须实际调用 publisher（以前为 0 次）。"""
    cap = _Capture()
    orch, db, sim = _bootstrap(publisher=cap)
    try:
        orch.advance(sim.id, expected_turn=0, idempotency_key="sse-1")
        assert cap.calls, "Defect-Z: advance() published no SSE events at all"
        # 所有推送均属于本 sim
        assert {s for s, _, _ in cap.calls} == {sim.id}
    finally:
        db.close()


def test_turn_started_and_completed_are_published_in_order():
    cap = _Capture()
    orch, db, sim = _bootstrap(publisher=cap)
    try:
        orch.advance(sim.id, expected_turn=0, idempotency_key="sse-2")
        types = cap.types()
        assert types[0] == "turn.started"
        assert types[-1] == "turn.completed"
        assert cap.of("turn.started")[0]["turn"] == 1
        assert cap.of("turn.completed")[0]["turn"] == 1
    finally:
        db.close()


def test_all_eleven_phases_published_in_canonical_order():
    """§3.1/§3.2.2 阶段顺序硬约束 + §11.28 phase_index 0~10。

    Commit 8 插入 INSUBORDINATION 后共十一个阶段；``_PHASE_INDEX`` 由
    ``TurnPhase`` 自动推导，因此序号仍与枚举顺序逐一对应。
    """
    cap = _Capture()
    orch, db, sim = _bootstrap(publisher=cap)
    try:
        orch.advance(sim.id, expected_turn=0, idempotency_key="sse-3")
        phases = [p["phase"] for p in cap.of("turn.phase_changed")]
        expected = [p.value for p in TurnPhase]
        assert phases == expected, f"phase order {phases} != {expected}"
        # phase_index 必须为 0~10 且与阶段名一致
        idx = [p["phase_index"] for p in cap.of("turn.phase_changed")]
        assert idx == list(range(11))
    finally:
        db.close()


def test_agent_status_published_for_every_country():
    cap = _Capture()
    orch, db, sim = _bootstrap(publisher=cap)
    try:
        orch.advance(sim.id, expected_turn=0, idempotency_key="sse-4")
        payloads = cap.of("agent.status_changed")
        assert len(payloads) == 8, f"expected 8 countries, got {len(payloads)}"
        assert len({p["country_id"] for p in payloads}) == 8
        for p in payloads:
            assert isinstance(p["repair_used"], bool)
            assert isinstance(p["degraded"], bool)
    finally:
        db.close()


def test_event_created_published_for_every_persisted_event():
    cap = _Capture()
    orch, db, sim = _bootstrap(publisher=cap)
    try:
        result = orch.advance(sim.id, expected_turn=0, idempotency_key="sse-5")
        created = cap.of("event.created")
        assert len(created) == result.events_count, (
            f"event.created {len(created)} != events_count {result.events_count}"
        )
    finally:
        db.close()


# ------------------------------------------------------------------ payload contract
def test_every_published_payload_matches_spec_1128_fields():
    cap = _Capture()
    orch, db, sim = _bootstrap(publisher=cap)
    try:
        orch.advance(sim.id, expected_turn=0, idempotency_key="sse-6")
        seen = set()
        for _, etype, payload in cap.calls:
            assert etype in _REQUIRED_FIELDS, f"undeclared SSE event {etype!r}"
            missing = _REQUIRED_FIELDS[etype] - set(payload)
            assert not missing, f"{etype} missing required fields {missing}"
            seen.add(etype)
        # 至少这四类必须在一个正常回合中出现
        assert {
            "turn.started", "turn.phase_changed", "agent.status_changed",
            "turn.completed",
        } <= seen
    finally:
        db.close()


def test_battle_resolved_payload_leaks_no_multipliers_or_casualties():
    """§11.28 硬约束：战斗事件载荷不含倍率与伤亡明细。

    默认场景无初始战争，因此直接验证契约：若本回合确实产生了战斗，
    则字段集必须严格等于白名单；无战斗时不得凭空产生该事件。
    """
    cap = _Capture()
    orch, db, sim = _bootstrap(publisher=cap)
    try:
        orch.advance(sim.id, expected_turn=0, idempotency_key="sse-7")
        forbidden = {
            "inputs", "attacker_losses", "defender_losses", "combat_score",
            "power_ratio", "surprise_bonus", "seeded_random", "rng_seed",
            "attack_power", "defense_power", "terrain_factor",
            "fortification_factor", "posture_factor", "intelligence_factor",
            "commitment", "committed_troops", "defending_troops",
        }
        for p in cap.of("battle.resolved"):
            assert set(p) == _REQUIRED_FIELDS["battle.resolved"], (
                f"battle.resolved fields drifted: {sorted(p)}"
            )
            assert not (set(p) & forbidden)
    finally:
        db.close()


# ------------------------------------------------------------------ safety
def test_no_events_published_when_turn_rolls_back():
    """单事务契约：回滚的回合不得推送幻象阶段/事件。"""
    cap = _Capture()
    orch, db, sim = _bootstrap(publisher=cap)
    original = economy_module.apply_upkeep

    def boom(world, turn, seq_start=0, prior_events=None):
        raise RuntimeError("injected UPKEEP failure")

    try:
        economy_module.apply_upkeep = boom
        try:
            with pytest.raises(TurnTransactionError):
                orch.advance(sim.id, expected_turn=0, idempotency_key="sse-boom")
        finally:
            economy_module.apply_upkeep = original

        # 只允许 simulation.failed；不得有任何阶段/事件/完成推送
        assert cap.types() == ["simulation.failed"], cap.types()
        failed = cap.of("simulation.failed")[0]
        assert failed["turn"] == 1
        assert failed["error_code"]
        # 不含堆栈与密钥
        assert "Traceback" not in failed["message"]
        assert "LLM_API_KEY" not in failed["message"]
    finally:
        db.close()


def test_conflict_and_idempotent_replay_do_not_publish_simulation_failed():
    cap = _Capture()
    orch, db, sim = _bootstrap(publisher=cap)
    try:
        orch.advance(sim.id, expected_turn=0, idempotency_key="sse-8")
        n_after_first = len(cap.calls)
        # 幂等重放：不重结算，也不重复推送
        orch.advance(sim.id, expected_turn=0, idempotency_key="sse-8")
        assert len(cap.calls) == n_after_first
        # expected_turn 冲突：409，不是模拟失败
        from app.engine.errors import TurnConflict

        with pytest.raises(TurnConflict):
            orch.advance(sim.id, expected_turn=0, idempotency_key="sse-9")
        assert "simulation.failed" not in cap.types()
    finally:
        db.close()


def test_publisher_none_keeps_backward_compatible_behaviour():
    orch, db, sim = _bootstrap(publisher=None)
    try:
        r = orch.advance(sim.id, expected_turn=0, idempotency_key="sse-10")
        assert r.turn == 1
    finally:
        db.close()


def test_publisher_exception_never_breaks_the_turn():
    """SSE 推送失败不得影响已提交的回合结果。"""
    def bad(sim_id, event_type, payload):
        raise RuntimeError("subscriber exploded")

    orch, db, sim = _bootstrap(publisher=bad)
    try:
        r = orch.advance(sim.id, expected_turn=0, idempotency_key="sse-11")
        assert r.turn == 1
    finally:
        db.close()


# ------------------------------------------------------------------ _sse.py fixes
def test_turn_log_records_published_events():
    b = SSEBroadcaster()
    b.publish("sim-1", "turn.started", {"turn": 1, "status": "RUNNING"})
    log = b.flush_turn_log()
    assert len(log) == 1
    assert log[0]["event"] == "turn.started"
    assert log[0]["data"]["simulation_id"] == "sim-1"
    # flush 后清空
    assert b.flush_turn_log() == []


def test_turn_log_loses_no_events_under_concurrent_publish_and_flush():
    """修复前：append 在锁外 + flush 非原子读-重置 → 静默丢事件。"""
    b = SSEBroadcaster()
    total = 500
    drained: list[dict] = []
    stop = threading.Event()

    def producer():
        for i in range(total):
            b.publish("sim-x", "event.created", {"i": i})
        stop.set()

    def consumer():
        while not stop.is_set():
            drained.extend(b.flush_turn_log())
        drained.extend(b.flush_turn_log())

    tp = threading.Thread(target=producer)
    tc = threading.Thread(target=consumer)
    tp.start()
    tc.start()
    tp.join()
    tc.join()
    drained.extend(b.flush_turn_log())

    got = sorted(m["data"]["i"] for m in drained)
    assert got == list(range(total)), f"lost {total - len(got)} events"


def test_format_sse_emits_valid_frame():
    frame = SSEBroadcaster.format_sse("turn.started", {"turn": 1})
    assert frame.startswith("event: turn.started\n")
    assert "data: " in frame
    assert frame.endswith("\n\n")
