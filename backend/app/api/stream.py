
"""Step 9: SSE stream endpoint.

GET /api/simulations/{id}/stream

事件类型与载荷严格对应§11.28。
"""
from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator

try:
    from fastapi import APIRouter, HTTPException
    from fastapi.responses import StreamingResponse
except ImportError:
    raise

from app.api._deps import get_db
from app.api._sse import get_broadcaster, SSEBroadcaster
from app.persistence.repositories import SimulationRepo
from app.domain.enums import Viewpoint

router = APIRouter(prefix="/api/simulations", tags=["stream"])


async def _sse_generator(
    sim_id: str,
    broadcaster: SSEBroadcaster,
    viewpoint: Viewpoint = Viewpoint.GOD_VIEW,
    country_id: str | None = None,
) -> AsyncIterator[str]:
    q: asyncio.Queue = asyncio.Queue(maxsize=512)
    broadcaster.add_queue(q)
    try:
        # Send a keep-alive comment immediately
        yield ": connected\n\n"
        while True:
            try:
                msg = await asyncio.wait_for(q.get(), timeout=15.0)
            except asyncio.TimeoutError:
                # Keep-alive ping
                yield ": ping\n\n"
                continue
            if msg is None:
                break  # server-side close signal
            event_type = msg.get("event", "message")
            data = msg.get("data", {})
            # Filter to sim_id
            if data.get("simulation_id") != sim_id:
                continue
            if viewpoint == Viewpoint.COUNTRY_VIEW:
                # §14.2：court.minute_created 与 agent.status_changed 同属带 country_id
                # 的国别事件，国家视角下只放行本国的，避免从「谁开了朝会」反推他国节奏。
                if (
                    event_type in {"agent.status_changed", "court.minute_created"}
                    and data.get("country_id") != country_id
                ):
                    continue
                if event_type in {"event.created", "battle.resolved"}:
                    yield SSEBroadcaster.format_sse(
                        "state.invalidated",
                        {"simulation_id": sim_id, "turn": data.get("turn")},
                    )
                    continue
            yield SSEBroadcaster.format_sse(event_type, data)
    finally:
        broadcaster.remove_queue(q)


@router.get("/{sim_id}/stream")
async def stream_simulation(
    sim_id: str,
    viewpoint: Viewpoint = Viewpoint.GOD_VIEW,
    country_id: str | None = None,
):
    """GET /api/simulations/{id}/stream -- SSE real-time event push."""
    db = get_db()
    with db.transaction() as tx:
        if SimulationRepo.get(tx, sim_id) is None:
            raise HTTPException(status_code=404, detail="simulation not found")
    if viewpoint == Viewpoint.COUNTRY_VIEW and not country_id:
        raise HTTPException(status_code=400, detail="COUNTRY_VIEW requires country_id")
    broadcaster = get_broadcaster()
    return StreamingResponse(
        _sse_generator(sim_id, broadcaster, viewpoint, country_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
