"""§11.26 裁定回归：不支持多模拟并行推进（进程级全局单槽）。

Step 13 新增。验证：
1. 同一时刻只允许一个模拟处于结算中 —— 第二个（不同 sim_id）调 advance 抛
   TurnAlreadyRunning（API 层映射 423）。
2. 同 sim 重入仍抛 TurnAlreadyRunning（行为不变）。
3. 全局槽在推进结束/异常后均释放，不死锁。
因沙箱无 fastapi，本文件在 TurnOrchestrator 层验证，不经 HTTP。
"""
from __future__ import annotations

import os
import tempfile
import threading

import pytest

from app.engine import turn_orchestrator as to_mod
from app.engine.errors import TurnAlreadyRunning
from app.engine.turn_orchestrator import TurnOrchestrator, global_turn_slot_holder
from app.persistence.database import Database
from app.scenarios.loader import load_scenario

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "scenarios", "default_world.yaml"
)


def _bootstrap(max_turns: int = 5):
    tmp = tempfile.NamedTemporaryFile(prefix="waragent_slot_", suffix=".sqlite", delete=False)
    tmp.close()
    db = Database(tmp.name)
    orch = TurnOrchestrator(db)
    lr = load_scenario(SCENARIO_PATH)
    sim = orch.bootstrap(lr.scenario, random_seed=7, max_turns=max_turns)
    return orch, db, sim


def test_second_simulation_rejected_while_another_is_running():
    """两个不同 sim_id：一个推进中时，另一个立即被拒。"""
    orch_a, _db_a, sim_a = _bootstrap()
    orch_b, _db_b, sim_b = _bootstrap()
    assert sim_a.id != sim_b.id

    inside = threading.Event()
    release = threading.Event()
    original = orch_a._advance_locked

    def slow_advance(sim_id, expected_turn, idempotency_key):
        inside.set()
        release.wait(timeout=5)
        return original(sim_id, expected_turn, idempotency_key)

    orch_a._advance_locked = slow_advance  # type: ignore[assignment]
    holder: dict[str, object] = {}

    def run_a():
        try:
            holder["result"] = orch_a.advance(sim_a.id, expected_turn=0, idempotency_key="a-0")
        except Exception as exc:  # pragma: no cover
            holder["error"] = exc

    t = threading.Thread(target=run_a, daemon=True)
    t.start()
    assert inside.wait(timeout=5), "advance A 未进入临界区"
    assert global_turn_slot_holder() == sim_a.id

    # 关键断言：不同模拟也不得并行结算
    with pytest.raises(TurnAlreadyRunning):
        orch_b.advance(sim_b.id, expected_turn=0, idempotency_key="b-0")

    release.set()
    t.join(timeout=10)
    assert "error" not in holder, holder.get("error")
    assert holder["result"].turn == 1
    # 槽已释放：现在 B 可以正常推进
    assert global_turn_slot_holder() is None
    result_b = orch_b.advance(sim_b.id, expected_turn=0, idempotency_key="b-0")
    assert result_b.turn == 1


def test_same_simulation_reentry_still_rejected():
    """同 sim 重入仍抛 TurnAlreadyRunning（与 Step 12 行为一致）。"""
    orch, _db, sim = _bootstrap()
    inside = threading.Event()
    release = threading.Event()
    original = orch._advance_locked

    def slow_advance(sim_id, expected_turn, idempotency_key):
        inside.set()
        release.wait(timeout=5)
        return original(sim_id, expected_turn, idempotency_key)

    orch._advance_locked = slow_advance  # type: ignore[assignment]

    def run():
        orch.advance(sim.id, expected_turn=0, idempotency_key="k-0")

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert inside.wait(timeout=5)
    with pytest.raises(TurnAlreadyRunning):
        orch.advance(sim.id, expected_turn=0, idempotency_key="k-0-dup")
    release.set()
    t.join(timeout=10)
    assert global_turn_slot_holder() is None


def test_global_slot_released_after_exception():
    """推进抛异常时全局槽必顶释放，不得死锁后续模拟。"""
    orch, _db, sim = _bootstrap()

    def boom(sim_id, expected_turn, idempotency_key):
        raise RuntimeError("boom")

    orch._advance_locked = boom  # type: ignore[assignment]
    with pytest.raises(RuntimeError):
        orch.advance(sim.id, expected_turn=0, idempotency_key="x")
    assert global_turn_slot_holder() is None
    assert to_mod._GLOBAL_TURN_SLOT.acquire(blocking=False)
    to_mod._GLOBAL_TURN_SLOT.release()
