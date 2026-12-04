"""施工文档 3.3.2：回合事务、幂等、回滚、阶段顺序。

本步（步骤 3）完成标准：模板命令（全 HOLD）连续推进 10 回合，无负值，
事件与快照齐全，重复 advance 不二次结算，人为异常触发整回合回滚。
"""
from __future__ import annotations

import os
import tempfile

import pytest

from app.domain.enums import SimulationStatus
from app.engine import economy as economy_module
from app.engine.errors import TurnConflict, TurnTransactionError
from app.engine.turn_orchestrator import TurnOrchestrator
from app.persistence.database import Database
from app.persistence.repositories import (
    AgentCallRepo,
    CommandRepo,
    EventRepo,
    SnapshotRepo,
)
from app.persistence.snapshots import load_world
from app.scenarios.loader import load_scenario, load_scenario_dict


SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios",
    "default_world.yaml",
)


def _fresh_orchestrator():
    tmp = tempfile.NamedTemporaryFile(prefix="waragent_orch_", suffix=".sqlite", delete=False)
    tmp.close()
    db = Database(tmp.name)
    orch = TurnOrchestrator(db)
    return orch, db


def _court_off_scenario():
    """默认世界已随第一步放量把 court_enabled 置为 true。

    本文件回归单一领袖（香草引擎）路径与向后兼容，故显式关闭朝廷开关；
    朝廷开启路径由 test_court_*.py 专门覆盖。
    """
    raw = load_scenario(SCENARIO_PATH).scenario.model_dump(mode="json")
    raw["court_enabled"] = False
    raw.pop("courts", None)
    raw.pop("court_constants", None)
    return load_scenario_dict(raw)


def _bootstrap():
    lr = _court_off_scenario()
    orch, db = _fresh_orchestrator()
    sim = orch.bootstrap(lr.scenario, random_seed=42, max_turns=10)
    return orch, db, sim


# ---------------------------------------------------------------- 10-turn HOLD run
def test_ten_hold_turns_stable_no_negatives():
    orch, db, sim = _bootstrap()
    try:
        for n in range(10):
            result = orch.advance(sim.id, expected_turn=n, idempotency_key=f"k-{n}")
            assert result.turn == n + 1
            assert "UPKEEP" in result.phase_results
            assert result.phase_results["UPKEEP"] > 0
        # 最终快照内无负值，归一化字段在 [0,1]
        with db.transaction() as tx:
            snap = SnapshotRepo.load_latest(tx, sim.id)
        assert snap is not None and snap.turn == 10
        world = load_world(snap.payload_json)
        assert world.simulation.current_turn == 10
        assert world.simulation.status is SimulationStatus.COMPLETED
        for c in world.countries.values():
            assert c.treasury >= 0
            assert c.food_stock >= 0
            assert c.manpower_available >= 0 and c.manpower_mobilized >= 0
            for name in ("industry", "stability", "war_exhaustion",
                         "diplomatic_reputation", "military_quality",
                         "readiness", "morale"):
                v = getattr(c, name)
                assert 0.0 <= v <= 1.0, f"{c.id}.{name}={v}"
        # 事件与快照齐全
        with db.transaction() as tx:
            assert EventRepo.count(tx, sim.id) >= 10 * 6 * len(world.countries) / 3  # 宋宏比例下限
            assert SnapshotRepo.count(tx, sim.id) == 11  # turn 0..10
            # 命令与 AgentCall stub 均写入
            assert CommandRepo.count(tx, sim.id) == 10 * len(world.countries)
            assert AgentCallRepo.count(tx, sim.id) == 10 * len(world.countries)
    finally:
        db.close()


# ---------------------------------------------------------------- Idempotency
def test_duplicate_advance_returns_same_result_no_double_settle():
    orch, db, sim = _bootstrap()
    try:
        r1 = orch.advance(sim.id, expected_turn=0, idempotency_key="key-A")
        with db.transaction() as tx:
            snap_count_1 = SnapshotRepo.count(tx, sim.id)
            event_count_1 = EventRepo.count(tx, sim.id)
        r2 = orch.advance(sim.id, expected_turn=0, idempotency_key="key-A")
        assert r1.model_dump() == r2.model_dump()
        with db.transaction() as tx:
            assert SnapshotRepo.count(tx, sim.id) == snap_count_1
            assert EventRepo.count(tx, sim.id) == event_count_1
    finally:
        db.close()


# ---------------------------------------------------------------- expected_turn
def test_expected_turn_mismatch_raises_conflict():
    orch, db, sim = _bootstrap()
    try:
        orch.advance(sim.id, expected_turn=0, idempotency_key="k0")
        with pytest.raises(TurnConflict):
            orch.advance(sim.id, expected_turn=0, idempotency_key="k-bad")
    finally:
        db.close()


# ---------------------------------------------------------------- Rollback
def test_full_turn_rolls_back_on_engine_exception(monkeypatch=None):
    """注入异常到 UPKEEP，整回合事务必须回滚：
    事件/快照/命令/AgentCall/幂等键均不得新增。
    """
    orch, db, sim = _bootstrap()
    try:
        # 保存基线（bootstrap 后已有 1 快照 turn=0）
        with db.transaction() as tx:
            snap_count_0 = SnapshotRepo.count(tx, sim.id)
            event_count_0 = EventRepo.count(tx, sim.id)
            command_count_0 = CommandRepo.count(tx, sim.id)
            agent_call_count_0 = AgentCallRepo.count(tx, sim.id)

        original = economy_module.apply_upkeep

        def boom(world, turn, seq_start=0):
            raise RuntimeError("injected UPKEEP failure")

        economy_module.apply_upkeep = boom
        try:
            with pytest.raises(TurnTransactionError):
                orch.advance(sim.id, expected_turn=0, idempotency_key="k-boom")
        finally:
            economy_module.apply_upkeep = original

        with db.transaction() as tx:
            assert SnapshotRepo.count(tx, sim.id) == snap_count_0
            assert EventRepo.count(tx, sim.id) == event_count_0
            assert CommandRepo.count(tx, sim.id) == command_count_0
            assert AgentCallRepo.count(tx, sim.id) == agent_call_count_0

        # 回滚后仍可以正常 advance（同样 expected_turn=0，新 key）
        r = orch.advance(sim.id, expected_turn=0, idempotency_key="k-ok")
        assert r.turn == 1
    finally:
        db.close()


# ---------------------------------------------------------------- Defect-V god events
def test_god_events_applied_to_world_before_upkeep():
    """Defect-V regression: god events queued via save_god_event must be applied
    to the world before upkeep in the same advance() call."""
    import tempfile
    from app.api._god_events import save_god_event, apply_god_events
    from app.persistence.repositories import SnapshotRepo
    from app.persistence.snapshots import load_world
    from app.engine.turn_orchestrator import TurnOrchestrator
    from app.persistence.database import Database
    from app.scenarios.loader import load_scenario

    tmp = tempfile.NamedTemporaryFile(prefix="god_ev_", suffix=".sqlite", delete=False)
    tmp.close()
    db = Database(tmp.name)
    orch = TurnOrchestrator(db)
    lr = load_scenario(SCENARIO_PATH)
    sim = orch.bootstrap(lr.scenario, random_seed=99, max_turns=5)
    try:
        # Get baseline food_stock for first country
        with db.transaction() as tx:
            snap0 = SnapshotRepo.load_latest(tx, sim.id)
        world0 = load_world(snap0.payload_json)
        cid = sorted(world0.countries.keys())[0]
        baseline_food = world0.countries[cid].food_stock

        # Schedule FOOD_SHORTAGE god event for turn 1
        with db.transaction() as tx:
            save_god_event(tx, sim.id, "FOOD_SHORTAGE", [cid], "high", 1)

        # Advance to turn 1
        orch.advance(sim.id, expected_turn=0, idempotency_key="gev-k0")

        with db.transaction() as tx:
            snap1 = SnapshotRepo.load_latest(tx, sim.id)
        world1 = load_world(snap1.payload_json)
        food_after = world1.countries[cid].food_stock

        # The god event (high=-1200) must have been applied.
        # Since upkeep also runs, food will be reduced by at least god event amount.
        assert food_after < baseline_food, (
            f"Defect-V: god event not applied; food {baseline_food} -> {food_after}"
        )
    finally:
        db.close()


# ---------------------------------------------------------------- G1: input snapshot for decisions
def test_decision_uses_post_god_event_and_post_upkeep_world():
    """§3.2：提示词/决策看到的不是上一回合结算前的旧世界。"""
    import copy

    import app.engine.turn_orchestrator as orchestrator_module
    from app.api._god_events import apply_god_events, save_god_event

    orch, db, sim = _bootstrap()
    try:
        with db.transaction() as tx:
            snap0 = SnapshotRepo.load_latest(tx, sim.id)
        assert snap0 is not None
        initial_world = load_world(snap0.payload_json)
        cid = sorted(initial_world.countries)[0]
        queued = {
            "template": "FISCAL_AID",
            "target_ids": [cid],
            "magnitude": "high",
        }
        with db.transaction() as tx:
            save_god_event(tx, sim.id, scheduled_turn=1, **queued)

        expected = copy.deepcopy(initial_world)
        apply_god_events([queued], expected.countries)
        expected, _ = economy_module.apply_upkeep(
            expected, 1, seq_start=0, prior_events=[]
        )

        seen_worlds = []
        original = orchestrator_module.decide_all_countries

        def spy(*, world, **kwargs):
            seen_worlds.append(copy.deepcopy(world))
            return original(world=world, **kwargs)

        orchestrator_module.decide_all_countries = spy
        try:
            result = orch.advance(sim.id, expected_turn=0, idempotency_key="post-upkeep-view")
        finally:
            orchestrator_module.decide_all_countries = original

        assert result.turn == 1
        assert len(seen_worlds) == 1
        seen = seen_worlds[0].countries[cid]
        wanted = expected.countries[cid]
        assert seen.treasury == wanted.treasury
        assert seen.food_stock == wanted.food_stock
        assert seen.stability == wanted.stability
    finally:
        db.close()


def test_changed_scheduled_inputs_rollback_before_commands_are_saved():
    """Stage C refuses to persist a decision when its scheduled inputs changed."""
    import app.engine.turn_orchestrator as orchestrator_module
    from app.api._god_events import save_god_event

    orch, db, sim = _bootstrap()
    try:
        with db.transaction() as tx:
            snap_count = SnapshotRepo.count(tx, sim.id)
            save_god_event(
                tx, sim.id, "FISCAL_AID", ["asteria"], "low", 1
            )

        original = orchestrator_module.decide_all_countries
        inserted = False

        def inject_new_input(*, world, **kwargs):
            nonlocal inserted
            if not inserted:
                inserted = True
                with db.transaction() as tx:
                    save_god_event(
                        tx, sim.id, "FOOD_SHORTAGE", ["asteria"], "low", 1
                    )
            return original(world=world, **kwargs)

        orchestrator_module.decide_all_countries = inject_new_input
        try:
            with pytest.raises(TurnTransactionError, match="scheduled god events changed"):
                orch.advance(sim.id, expected_turn=0, idempotency_key="changed-inputs")
        finally:
            orchestrator_module.decide_all_countries = original

        with db.transaction() as tx:
            assert SnapshotRepo.count(tx, sim.id) == snap_count
            assert CommandRepo.count(tx, sim.id) == 0
            assert AgentCallRepo.count(tx, sim.id) == 0
            queued = tx.execute(
                "SELECT COUNT(*) AS n FROM god_event_queue WHERE simulation_id = ?",
                (sim.id,),
            ).fetchone()["n"]
        assert queued == 2
    finally:
        db.close()
