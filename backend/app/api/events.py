
"""Step 9: domain event query endpoint.

GET /api/simulations/{id}/events?from_turn&to_turn&domain&country_id&war_id
"""
from __future__ import annotations

try:
    from fastapi import APIRouter, HTTPException, Query
except ImportError:
    raise

import json
from typing import Optional

from app.domain.enums import EventDomain, Viewpoint
from app.domain.events import DomainEvent
from app.api._deps import get_db
from app.api._projections import filter_event_visible
from app.persistence.repositories import SimulationRepo

router = APIRouter(prefix="/api/simulations", tags=["events"])


@router.get("/{sim_id}/events")
def list_events(
    sim_id: str,
    from_turn: Optional[int] = Query(default=None),
    to_turn: Optional[int] = Query(default=None),
    domain: Optional[EventDomain] = Query(default=None),
    country_id: Optional[str] = Query(default=None),
    war_id: Optional[str] = Query(default=None),
    viewpoint: Viewpoint = Query(default=Viewpoint.GOD_VIEW),
):
    if from_turn is not None and to_turn is not None and from_turn > to_turn:
        raise HTTPException(status_code=400, detail="from_turn must be <= to_turn")
    if viewpoint == Viewpoint.COUNTRY_VIEW and not country_id:
        raise HTTPException(status_code=400, detail="COUNTRY_VIEW requires country_id")
    db = get_db()
    with db.transaction() as tx:
        if SimulationRepo.get(tx, sim_id) is None:
            raise HTTPException(status_code=404, detail="simulation not found")
        # Build query
        clauses = ["simulation_id=?"]
        params: list = [sim_id]
        if from_turn is not None:
            clauses.append("turn>=?")
            params.append(from_turn)
        if to_turn is not None:
            clauses.append("turn<=?")
            params.append(to_turn)
        if domain is not None:
            clauses.append("domain=?")
            params.append(domain.value)
        where = " AND ".join(clauses)
        rows = tx.execute(
            f"SELECT payload_json FROM domain_events WHERE {where} ORDER BY turn, sequence",
            params,
        ).fetchall()

    results = []
    for r in rows:
        payload = json.loads(r["payload_json"])
        # Viewpoint filter
        if not filter_event_visible(payload, viewpoint, country_id):
            continue
        if viewpoint == Viewpoint.COUNTRY_VIEW:
            payload = dict(payload)
            actors = payload.get("actor_country_ids", [])
            subjects = payload.get("subject_ids", [])
            involved = country_id in actors or country_id in subjects
            # 战争精确倍率由 BattleBreakdown 的视角投影负责；时间线只给安全审计键。
            if payload.get("domain") == EventDomain.WAR.value or not involved:
                safe_keys = {
                    "battle_id", "front_id", "war_id", "region_id", "action", "outcome",
                    "control_changed", "control_status", "agreement_id", "proposal_id", "type", "status",
                }
                impact = payload.get("numeric_impact", {})
                payload["numeric_impact"] = {k: v for k, v in impact.items() if k in safe_keys}
            if country_id not in actors:
                payload["source_command_id"] = None
        # country_id filter (actor or subject)
        if country_id and viewpoint == Viewpoint.COUNTRY_VIEW:
            actors = payload.get("actor_country_ids", [])
            subjects = payload.get("subject_ids", [])
            # Include events where country is actor or subject, or PUBLIC events
            vis = payload.get("visibility")
            if vis != "PUBLIC" and country_id not in actors and country_id not in subjects:
                # Still include: COUNTRY_VIEW filter_event_visible already checks visibility list
                pass  # keep -- visibility already filtered above
        # war_id filter
        if war_id:
            ni = payload.get("numeric_impact", {})
            if ni.get("war_id") != war_id and war_id not in payload.get("subject_ids", []):
                continue
        results.append(payload)
    return results
