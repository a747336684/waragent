"""advance_turn 暂停门控回归（Step 12 补齐：修复“暂停仍可推进”的缺口）。

不依赖 FastAPI TestClient（本地 runner 不支持该 fixture）；直接调用路由函数本体。
"""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone

import pytest

pytest.importorskip("fastapi", reason="requires fastapi")
from app.api import _deps
from app.api.turns import AdvanceTurnRequest, advance_turn
from app.domain.enums import SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.persistence.repositories import SimulationRepo, SnapshotRepo, TurnRepo
from app.persistence.snapshots import dump_world
from app.domain.events import Snapshot
from app.scenarios.loader import load_scenario

try:
    from fastapi import HTTPException
except ImportError:  # pragma: no cover
    raise

import uuid

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)


def _bootstrap_sim(status: SimulationStatus) -> str:
    tmp = tempfile.NamedTemporaryFile(prefix="waragent_pausegate_", suffix=".sqlite", delete=False)
    tmp.close()
    db = _deps.init_db(tmp.name)
    lr = load_scenario(SCENARIO_PATH)
    sim = Simulation(
        id=uuid.uuid4().hex,
        scenario_id=lr.scenario.scenario_id,
        status=status,
        current_turn=0,
        max_turns=10,
        random_seed=lr.scenario.random_seed,
        created_at=datetime.now(timezone.utc),
    )
    world = WorldState.from_scenario(sim, lr.scenario)
    with db.transaction() as tx:
        SimulationRepo.save(tx, sim)
        SnapshotRepo.save(
            tx,
            Snapshot(
                simulation_id=sim.id, turn=0,
                payload_json=dump_world(world),
                created_at=datetime.now(timezone.utc),
            ),
        )
        TurnRepo.save(tx, sim.id, 0)
    return sim.id


def test_advance_turn_rejects_when_paused():
    sim_id = _bootstrap_sim(SimulationStatus.PAUSED)
    with pytest.raises(HTTPException) as exc_info:
        advance_turn(sim_id, AdvanceTurnRequest(expected_turn=0, idempotency_key="k1"))
    assert exc_info.value.status_code == 409


def test_advance_turn_rejects_when_created_not_started():
    sim_id = _bootstrap_sim(SimulationStatus.CREATED)
    with pytest.raises(HTTPException) as exc_info:
        advance_turn(sim_id, AdvanceTurnRequest(expected_turn=0, idempotency_key="k1"))
    assert exc_info.value.status_code == 409


def test_advance_turn_rejects_when_completed():
    sim_id = _bootstrap_sim(SimulationStatus.COMPLETED)
    with pytest.raises(HTTPException) as exc_info:
        advance_turn(sim_id, AdvanceTurnRequest(expected_turn=0, idempotency_key="k1"))
    assert exc_info.value.status_code == 409


def test_advance_turn_succeeds_when_running():
    sim_id = _bootstrap_sim(SimulationStatus.RUNNING)
    result = advance_turn(sim_id, AdvanceTurnRequest(expected_turn=0, idempotency_key="k1"))
    assert result["turn"] == 1


def test_advance_turn_404_for_unknown_simulation():
    _bootstrap_sim(SimulationStatus.RUNNING)  # 仅为初始化 db
    with pytest.raises(HTTPException) as exc_info:
        advance_turn("does-not-exist", AdvanceTurnRequest(expected_turn=0, idempotency_key="k1"))
    assert exc_info.value.status_code == 404
