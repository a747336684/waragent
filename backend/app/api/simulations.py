
"""Step 9: Simulation CRUD + start/pause/inject endpoints.

GET  /api/simulations/{id}
POST /api/simulations
POST /api/simulations/{id}/start
POST /api/simulations/{id}/pause
POST /api/simulations/{id}/events/inject
GET  /api/simulations/{id}/state
GET  /api/simulations/{id}/scoreboard
GET  /api/simulations/{id}/agent-calls
"""
from __future__ import annotations

from typing import Optional

try:
    from fastapi import APIRouter, HTTPException, Query
    from fastapi.responses import JSONResponse
except ImportError:  # pragma: no cover
    raise

from pydantic import BaseModel, Field

from app.domain.enums import GodEventTemplate, SimulationStatus, Viewpoint
from app.engine.scoring import compute_scores
from app.domain.models import Simulation
from app.persistence.database import Database, delete_simulation_scoped_rows
from app.persistence.repositories import (
    AgentCallRepo,
    SimulationRepo,
    SnapshotRepo,
)
from app.persistence.snapshots import load_world
from app.scenarios.loader import ScenarioSchemaError, load_scenario
from app.api._projections import project_state
from app.api._god_events import build_god_event_preview, save_god_event
from app.api._deps import get_db

import uuid
from datetime import datetime, timezone

router = APIRouter(prefix="/api/simulations", tags=["simulations"])


from app.domain.constants import MAX_TURNS_LIMIT
from app.domain.ruleset import RulesetError
from app.api._simulation_ruleset import apply_requested_ruleset

# ---- DTOs -----------------------------------------------------------------
class CreateSimulationRequest(BaseModel):
    """创建模拟。三种场景来源（任选一种）：

    1. `scenario_id`：使用服务端 `scenarios/<id>.yaml`（旧行为）。
    2. `scenario`：前端直接传入完整场景 JSON（前端建世界，无需服务端文件）。
    3. `scenario_yaml`：前端传入 YAML 文本（可在页面上直接粘贴/编辑）。
    """

    scenario_id: Optional[str] = Field(default=None, min_length=1)
    scenario: Optional[dict] = None
    scenario_yaml: Optional[str] = None
    random_seed: Optional[int] = None
    # X-A-1：上限不再写 50，而是跟着 ``domain/constants.MAX_TURNS_LIMIT``（1000）。
    # 机制 11/15 要跑得出来靠的是长局（classical 一回合一年，一朝几十回合），
    # 而 ``scenarios/loader.py`` 早就用的是同一个常量；两处不同只会让地道参数能过、
    # API 参数过不了。缺省仍由情境决定（下方 ``or sc.max_turns or 50`` 不动）。
    max_turns: Optional[int] = Field(default=None, ge=1, le=MAX_TURNS_LIMIT)
    # X-A-5：建局时指定规则包。为 ``None`` 时完全不碰情境里的值，
    # 因此 ``ruleset_id`` 仍为空串的旧情境逐字节走旧路径（契约 §4.3）。
    ruleset_id: Optional[str] = None


class InjectEventRequest(BaseModel):
    template: GodEventTemplate
    target_ids: list[str] = Field(min_length=1)
    magnitude: str = "medium"  # low | medium | high


# ---- helpers --------------------------------------------------------------
def _load_sim_or_404(tx, sim_id: str) -> dict:
    row = SimulationRepo.get(tx, sim_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"simulation {sim_id!r} not found")
    return row


# ---- routes ---------------------------------------------------------------
@router.get("")
def list_simulations():
    """返回最近创建的模拟，避免入口页请求集合资源时得到 405。"""
    db = get_db()
    with db.transaction() as tx:
        rows = tx.execute("SELECT * FROM simulations ORDER BY created_at DESC").fetchall()
    return [dict(row) for row in rows]


@router.post("", status_code=201)
def create_simulation(body: CreateSimulationRequest):
    """POST /api/simulations -- create a new simulation."""
    from app.scenarios.loader import load_scenario, load_scenario_dict, load_scenario_text
    from pathlib import Path

    try:
        if body.scenario is not None:
            # 前端建世界：直接提交场景对象，服务端只做校验与持久化。
            result = load_scenario_dict(dict(body.scenario))
        elif body.scenario_yaml is not None and body.scenario_yaml.strip():
            result = load_scenario_text(body.scenario_yaml)
        elif body.scenario_id:
            # 从源码位置定位项目根目录；不可依赖开发机上的固定结对路径。
            base = Path(__file__).resolve().parents[3] / "scenarios"
            candidate = base / f"{body.scenario_id}.yaml"
            if not candidate.exists():
                raise HTTPException(
                    status_code=400, detail=f"scenario {body.scenario_id!r} not found"
                )
            result = load_scenario(candidate)
        else:
            raise HTTPException(
                status_code=400,
                detail="需提供 scenario_id、scenario（JSON）或 scenario_yaml 之一",
            )
    except ScenarioSchemaError as exc:
        raise HTTPException(status_code=400, detail={"errors": exc.errors})

    sc = result.scenario
    try:
        # 【自行决断 D-168】覆盖前先把规则包加载一次，加不上就回 400。
        # 理由：``load_scenario`` 里的规则包校验只对**情境里写的** ``ruleset_id`` 生效；
        # 这里绕过了那道校验，不自己补上的话，一个拼错的 id 会一路活到跑局中间
        # 才炸，而那时已经存了快照。快失败比晚失败便宜。
        sc = apply_requested_ruleset(sc, body.ruleset_id)
    except (RulesetError, OSError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"ruleset_id={body.ruleset_id} \u52a0\u8f7d\u5931\u8d25\uff1a{exc}",
        )
    seed = body.random_seed if body.random_seed is not None else sc.random_seed
    max_turns = body.max_turns or sc.max_turns or 50

    from app.domain.world import WorldState
    sim = Simulation(
        id=str(uuid.uuid4()),
        scenario_id=body.scenario_id or sc.scenario_id,
        status=SimulationStatus.CREATED,
        current_turn=0,
        max_turns=max_turns,
        random_seed=seed,
        created_at=datetime.now(timezone.utc),
    )
    world = WorldState.from_scenario(sim, sc)
    from app.persistence.snapshots import dump_world
    from app.domain.events import Snapshot

    db = get_db()
    with db.transaction() as tx:
        SimulationRepo.save(tx, sim)
        from app.persistence.repositories import SnapshotRepo, TurnRepo
        snap = Snapshot(simulation_id=sim.id, turn=0,
                        payload_json=dump_world(world),
                        created_at=datetime.now(timezone.utc))
        SnapshotRepo.save(tx, snap)
        TurnRepo.save(tx, sim.id, 0)

    return sim.model_dump()


@router.get("/{sim_id}")
def get_simulation(sim_id: str):
    """GET /api/simulations/{id}"""
    db = get_db()
    with db.transaction() as tx:
        row = _load_sim_or_404(tx, sim_id)
    return row


# 从 persistence 层集中维护带 simulation_id 的表清单，避免新增迁移表后 API 清理遗漏。


@router.delete("/{sim_id}")
def delete_simulation(sim_id: str):
    """DELETE /api/simulations/{id} -- 永久删除一个世界及其全部历史。

    一事务内按表清理，避免留下孤儿回合 / 事件 / 快照。删除后不可恢复。
    返回各表实际删除行数，便于前端如实告知而不是笼统报“成功”。
    """
    db = get_db()
    deleted: dict[str, int] = {}
    with db.transaction() as tx:
        _load_sim_or_404(tx, sim_id)
        deleted.update(delete_simulation_scoped_rows(tx, sim_id))
        cur = tx.execute("DELETE FROM simulations WHERE id=?", (sim_id,))
        deleted["simulations"] = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
    return {"simulation_id": sim_id, "deleted": deleted}


@router.post("/{sim_id}/start")
def start_simulation(sim_id: str):
    """POST /api/simulations/{id}/start  (CREATED|PAUSED -> RUNNING)"""
    # 不在这里探测 /models：不少 OpenAI 兼容代理只实现 chat/completions，
    # 但仍可正常运行。真实调用失败会由回合推进接口如实返回，避免启动阶段误报 503。

    db = get_db()
    with db.transaction() as tx:
        row = _load_sim_or_404(tx, sim_id)
        status = SimulationStatus(row["status"])
        if status not in (SimulationStatus.CREATED, SimulationStatus.PAUSED):
            raise HTTPException(status_code=409, detail=f"cannot start simulation in status {status!r}")
        tx.execute(
            "UPDATE simulations SET status=? WHERE id=?",
            (SimulationStatus.RUNNING.value, sim_id),
        )
    row["status"] = SimulationStatus.RUNNING.value
    return row


@router.post("/{sim_id}/pause")
def pause_simulation(sim_id: str):
    """POST /api/simulations/{id}/pause  (RUNNING -> PAUSED)"""
    db = get_db()
    with db.transaction() as tx:
        row = _load_sim_or_404(tx, sim_id)
        status = SimulationStatus(row["status"])
        if status != SimulationStatus.RUNNING:
            raise HTTPException(status_code=409, detail=f"cannot pause simulation in status {status!r}")
        tx.execute(
            "UPDATE simulations SET status=? WHERE id=?",
            (SimulationStatus.PAUSED.value, sim_id),
        )
    row["status"] = SimulationStatus.PAUSED.value
    return row


@router.post("/{sim_id}/events/inject")
def inject_god_event(sim_id: str, body: InjectEventRequest):
    """POST /api/simulations/{id}/events/inject -- schedule a god event."""
    db = get_db()
    with db.transaction() as tx:
        row = _load_sim_or_404(tx, sim_id)
        current_turn = int(row["current_turn"])
        # Validate targets exist in world
        snap = SnapshotRepo.load_latest(tx, sim_id)
        if snap is None:
            raise HTTPException(status_code=404, detail="no snapshot found")
        world = load_world(snap.payload_json)
        for tid in body.target_ids:
            if tid not in world.countries and tid not in world.regions:
                raise HTTPException(status_code=400, detail=f"target {tid!r} not found")
        scheduled_turn = current_turn + 1
        try:
            preview = build_god_event_preview(
                body.template, body.target_ids, body.magnitude, scheduled_turn
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        save_god_event(tx, sim_id, body.template.value,
                       body.target_ids, body.magnitude, scheduled_turn)
    return {"preview": preview, "scheduled_turn": scheduled_turn}


@router.get("/{sim_id}/state")
def get_state(
    sim_id: str,
    turn: Optional[int] = Query(default=None),
    viewpoint: Viewpoint = Query(default=Viewpoint.GOD_VIEW),
    country_id: Optional[str] = Query(default=None),
):
    """GET /api/simulations/{id}/state?turn&viewpoint&country_id"""
    if viewpoint == Viewpoint.COUNTRY_VIEW and country_id is None:
        raise HTTPException(status_code=400, detail="COUNTRY_VIEW requires country_id")
    db = get_db()
    with db.transaction() as tx:
        _load_sim_or_404(tx, sim_id)
        if turn is not None:
            snap = SnapshotRepo.load(tx, sim_id, turn)
        else:
            snap = SnapshotRepo.load_latest(tx, sim_id)
        if snap is None:
            raise HTTPException(status_code=404, detail="snapshot not found for that turn")
    world = load_world(snap.payload_json)
    return project_state(world, viewpoint, country_id)


@router.get("/{sim_id}/scoreboard")
def get_scoreboard(sim_id: str, turn: Optional[int] = Query(default=None)):
    """§26 终局计分榜：领土（六边形格数）+ 经济（国库与粮食）。

    计分本身是公开信息（领土归属、实力排名），不做视角过滤；
    不传 turn 时返回最新快照的得分。
    """
    db = get_db()
    with db.transaction() as tx:
        _load_sim_or_404(tx, sim_id)
        if turn is not None:
            snap = SnapshotRepo.load(tx, sim_id, turn)
        else:
            snap = SnapshotRepo.load_latest(tx, sim_id)
        if snap is None:
            raise HTTPException(status_code=404, detail="snapshot not found for that turn")
    world = load_world(snap.payload_json)
    board = compute_scores(world)
    out = board.to_dict()
    out["simulation_id"] = sim_id
    out["final"] = world.simulation.status is SimulationStatus.COMPLETED
    return out


@router.get("/{sim_id}/agent-calls")
def list_agent_calls(
    sim_id: str,
    turn: Optional[int] = Query(default=None),
    viewpoint: Viewpoint = Query(default=Viewpoint.GOD_VIEW),
    country_id: Optional[str] = Query(default=None),
):
    """Agent 调用与冻结命令记录；国家视角只允许读取本国。"""
    if viewpoint == Viewpoint.COUNTRY_VIEW and not country_id:
        raise HTTPException(status_code=400, detail="COUNTRY_VIEW requires country_id")
    db = get_db()
    with db.transaction() as tx:
        _load_sim_or_404(tx, sim_id)
        clauses = ["simulation_id=?"]
        params: list = [sim_id]
        if turn is not None:
            clauses.append("turn=?"); params.append(turn)
        if country_id is not None:
            clauses.append("country_id=?"); params.append(country_id)
        rows = tx.execute(
            f"SELECT payload_json FROM agent_calls WHERE {' AND '.join(clauses)} ORDER BY created_at", params
        ).fetchall()
        command_rows = tx.execute(
            f"SELECT turn, country_id, payload_json FROM commands WHERE {' AND '.join(clauses)}", params
        ).fetchall()
    import json
    calls = [json.loads(r["payload_json"]) for r in rows]
    command_by_key = {(int(r["turn"]), r["country_id"]): json.loads(r["payload_json"]) for r in command_rows}
    for c in calls:
        c["command"] = command_by_key.get((int(c["turn"]), c["country_id"]))
    if viewpoint != Viewpoint.GOD_VIEW:
        for c in calls:
            c.pop("raw_response", None)
    return calls
