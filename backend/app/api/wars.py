
"""Step 9: war/battle endpoints.

GET /api/simulations/{id}/wars
GET /api/simulations/{id}/wars/{war_id}
"""
from __future__ import annotations

try:
    from fastapi import APIRouter, HTTPException, Query
except ImportError:
    raise

from typing import Optional

from app.domain.enums import Viewpoint
from app.api._deps import get_db
from app.api._projections import project_battle, redact_raw_battle
from app.persistence.repositories import SimulationRepo, SnapshotRepo
from app.persistence.snapshots import load_world

router = APIRouter(prefix="/api/simulations", tags=["wars"])


@router.get("/{sim_id}/wars")
def list_wars(
    sim_id: str,
    viewpoint: Viewpoint = Query(default=Viewpoint.GOD_VIEW),
    country_id: Optional[str] = Query(default=None),
):
    db = get_db()
    with db.transaction() as tx:
        if SimulationRepo.get(tx, sim_id) is None:
            raise HTTPException(status_code=404, detail="simulation not found")
        snap = SnapshotRepo.load_latest(tx, sim_id)
    if snap is None:
        raise HTTPException(status_code=404, detail="no snapshot")
    world = load_world(snap.payload_json)
    wars_out = []
    for w in world.wars.values():
        wd = w.model_dump()
        if viewpoint == Viewpoint.COUNTRY_VIEW and country_id:
            if country_id not in w.attackers and country_id not in w.defenders:
                wd["war_score_by_country"] = {}
        wars_out.append(wd)
    return wars_out


@router.get("/{sim_id}/wars/{war_id}")
def get_war(
    sim_id: str,
    war_id: str,
    viewpoint: Viewpoint = Query(default=Viewpoint.GOD_VIEW),
    country_id: Optional[str] = Query(default=None),
):
    db = get_db()
    with db.transaction() as tx:
        if SimulationRepo.get(tx, sim_id) is None:
            raise HTTPException(status_code=404, detail="simulation not found")
        snap = SnapshotRepo.load_latest(tx, sim_id)
        # Battles for this war
        battle_rows = tx.execute(
            "SELECT payload_json FROM battles WHERE simulation_id=?",
            (sim_id,),
        ).fetchall()
    if snap is None:
        raise HTTPException(status_code=404, detail="no snapshot")
    world = load_world(snap.payload_json)
    if war_id not in world.wars:
        raise HTTPException(status_code=404, detail=f"war {war_id!r} not found")
    w = world.wars[war_id]
    wd = w.model_dump()
    if viewpoint == Viewpoint.COUNTRY_VIEW and country_id:
        if country_id not in w.attackers and country_id not in w.defenders:
            wd["war_score_by_country"] = {}

    import json
    from app.domain.models import Battle
    battles_for_war = []
    for r in battle_rows:
        try:
            b = Battle.model_validate_json(r["payload_json"])
        except Exception:
            raw = json.loads(r["payload_json"])
            if raw.get("war_id") != war_id:
                continue
            # 兜底路径也必须过视角投影：国家视角下敌方 BattleInputs 倍率
            # 不得因为 payload 解析失败而整体泄漏（§11.25 / §11.28）。
            if viewpoint == Viewpoint.COUNTRY_VIEW:
                raw = redact_raw_battle(raw, country_id)
            battles_for_war.append(raw)
            continue
        if b.war_id != war_id:
            continue
        battles_for_war.append(project_battle(b, viewpoint, country_id))

    wd["battles"] = battles_for_war
    return wd
