"""朝议查询接口（施工文档 §14.1）。

两个端点：

- ``GET /api/simulations/{simulation_id}/court-minutes?turn=&country_id=``
  返回纪要列表，两个参数可任意组合；**默认最新回合**。
- ``GET /api/simulations/{simulation_id}/court-state?country_id=``
  只返回在任姓名、席位、信任档位、任期、上一回读。

真正的过滤与脱敏逻辑全在 :mod:`app.api._projections`（不依赖 fastapi），
本模块只负责路由、参数校验与 404，以便在无 fastapi 的环境里也能单测投影。
"""
from __future__ import annotations

try:
    from fastapi import APIRouter, HTTPException, Query
except ImportError:
    raise

from typing import Any, Optional

from app.api._deps import get_db
from app.api._projections import project_court_minute, project_court_state
from app.persistence.repositories import CourtMinuteRepo, SimulationRepo, SnapshotRepo
from app.persistence.snapshots import load_world

router = APIRouter(prefix="/api/simulations", tags=["court"])


def _latest_minute_turn(tx, sim_id: str) -> Optional[int]:
    """取该模拟中**确实存在纪要**的最大回合号。

    不用 ``simulation.current_turn``：朝廷关闭时世界会继续推进而纪要不产生，
    那样「默认最新回合」会恒返空列表。

    Args:
        tx: 数据库连接。
        sim_id: 模拟 ID。

    Returns:
        最大回合号；一份纪要也没有时返回 ``None``。
    """
    row = tx.execute(
        "SELECT MAX(turn) AS t FROM court_minutes WHERE simulation_id = ?",
        (sim_id,),
    ).fetchone()
    if not row or row["t"] is None:
        return None
    return int(row["t"])


@router.get("/{sim_id}/court-minutes")
def list_court_minutes(
    sim_id: str,
    turn: Optional[int] = Query(default=None, ge=0),
    country_id: Optional[str] = Query(default=None),
) -> list[dict[str, Any]]:
    """查询朝议纪要（§14.1）。

    四种组合：

    - 都不给：最新一个有纪要的回合的全部国家。
    - 只给 ``turn``：该回合的全部国家（按 country_id 升序）。
    - 只给 ``country_id``：该国的全部历史（按 turn 升序）。
    - 都给：最多一份。

    Args:
        sim_id: 模拟 ID。
        turn: 可选回合过滤。
        country_id: 可选国家过滤。

    Returns:
        玩家安全的纪要 dict 列表；无匹配时为空列表（不报 404）。

    Raises:
        HTTPException: 404，模拟不存在。
    """
    db = get_db()
    with db.transaction() as tx:
        if SimulationRepo.get(tx, sim_id) is None:
            raise HTTPException(status_code=404, detail="simulation not found")
        if country_id and turn is not None:
            one = CourtMinuteRepo.get(tx, sim_id, turn, country_id)
            minutes = [one] if one is not None else []
        elif country_id:
            minutes = CourtMinuteRepo.list_for_country(tx, sim_id, country_id)
        else:
            effective_turn = turn if turn is not None else _latest_minute_turn(tx, sim_id)
            minutes = (
                []
                if effective_turn is None
                else CourtMinuteRepo.list_by_turn(tx, sim_id, effective_turn)
            )
    return [project_court_minute(m) for m in minutes]


@router.get("/{sim_id}/court-state")
def get_court_state(
    sim_id: str,
    country_id: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """查询当前朝廷在任情况（§14.1）。

    取最新快照里的 ``world.courts``。朝廷未开启时 ``countries`` 为空列表，
    这是合法状态，不是错误。

    Args:
        sim_id: 模拟 ID。
        country_id: 可选国家过滤；给定但该国无朝廷状态时报 404。

    Returns:
        ``{"turn": int, "countries": […]}``；返回形状不随过滤参数变化。

    Raises:
        HTTPException: 404，模拟不存在 / 尚无快照 / 指定国家无朝廷状态。
    """
    db = get_db()
    with db.transaction() as tx:
        if SimulationRepo.get(tx, sim_id) is None:
            raise HTTPException(status_code=404, detail="simulation not found")
        snap = SnapshotRepo.load_latest(tx, sim_id)
    if snap is None:
        raise HTTPException(status_code=404, detail="no snapshot for this simulation")

    world = load_world(snap.payload_json)
    courts = getattr(world, "courts", None) or {}
    if country_id:
        state = courts.get(country_id)
        if state is None:
            raise HTTPException(
                status_code=404, detail=f"no court state for country {country_id}"
            )
        selected = [state]
    else:
        selected = [courts[cid] for cid in sorted(courts.keys())]
    return {
        "turn": snap.turn,
        "countries": [project_court_state(s) for s in selected],
    }


__all__ = ["get_court_state", "list_court_minutes", "router"]
