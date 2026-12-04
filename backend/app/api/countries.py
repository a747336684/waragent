
"""Step 9: country detail endpoints. Step 11 (Package J): 追加 agreements/proposals/fronts
投影字段，供前端 CountryDrawer 外交/军事标签使用（附加只读字段，不改变既有字段/契约）。
"""
from __future__ import annotations

try:
    from fastapi import APIRouter, HTTPException, Query
except ImportError:  # pragma: no cover
    raise

from typing import Optional

from app.domain.enums import Viewpoint
from app.api._deps import get_db
from app.api._projections import _unit_band, clip_front, confidence_to_interval, country_bands
from app.persistence.repositories import SnapshotRepo, SimulationRepo
from app.persistence.snapshots import load_world

router = APIRouter(prefix="/api/simulations", tags=["countries"])


@router.get("/{sim_id}/countries/{country_id}")
def get_country(
    sim_id: str,
    country_id: str,
    viewpoint: Viewpoint = Query(default=Viewpoint.GOD_VIEW),
    viewpoint_country_id: Optional[str] = Query(default=None),
):
    """GET /api/simulations/{id}/countries/{country_id}

    Step 13 加固（Step 11 遗留项）：
    - `viewpoint_country_id` 为观察者国家 id。国家视角下查看他国时，服务端直接裁剪
      精确数值（treasury / food_stock / manpower_* / 归一化字段），仅返回档位词，
      不再依赖前端 CountryDrawer 自行拦截。
    - `treasury_band` / `food_band` 由服务端按回合 0 快照为 baseline 计算（§11.25）。
    - `fronts` 内 *_by_country 字典在国家视角下仅保留自方阵营键。

    Args:
        sim_id: 模拟 id。
        country_id: 被查看的国家 id。
        viewpoint: 视角（god_view / country_view）。
        viewpoint_country_id: 观察者国家 id；国家视角下缺省视为等于 country_id。

    Returns:
        dict: 国家详情投影（含 agreements / proposals / fronts 与 band 字段）。

    Raises:
        HTTPException: 404（模拟/快照/国家不存在）。
    """
    db = get_db()
    with db.transaction() as tx:
        if SimulationRepo.get(tx, sim_id) is None:
            raise HTTPException(status_code=404, detail="simulation not found")
        snap = SnapshotRepo.load_latest(tx, sim_id)
        base_snap = SnapshotRepo.load(tx, sim_id, 0)
    if snap is None:
        raise HTTPException(status_code=404, detail="no snapshot")
    world = load_world(snap.payload_json)
    if country_id not in world.countries:
        raise HTTPException(status_code=404, detail=f"country {country_id!r} not found")

    baseline_country = None
    if base_snap is not None:
        try:
            baseline_country = load_world(base_snap.payload_json).countries.get(country_id)
        except Exception:  # pragma: no cover - 快照损坏时退化为自身 baseline
            baseline_country = None

    c = world.countries[country_id]
    cd = c.model_dump()
    cd.update(country_bands(c, baseline_country))

    viewer = viewpoint_country_id or (country_id if viewpoint == Viewpoint.COUNTRY_VIEW else None)
    is_foreign_view = viewpoint == Viewpoint.COUNTRY_VIEW and viewer is not None and viewer != country_id

    if is_foreign_view:
        # 服务端裁剪：他国精确数值一律不出网关，仅保留档位词。
        for key in ("treasury", "food_stock", "manpower_available", "manpower_mobilized",
                    "stability", "war_exhaustion", "military_quality"):
            if key in cd:
                cd[key] = None
        cd["_country_view_redacted"] = True

    # ---- Step 11 (Package J): CountryDrawer 外交/军事标签所需的关联数据 ----
    agreements = [a for a in world.agreements.values() if country_id in a.parties]
    proposals = [
        p for p in world.proposals.values()
        if country_id == p.sender or country_id in p.recipients
    ]
    fronts = [
        f for f in world.fronts.values()
        if country_id in f.side_a_countries or country_id in f.side_b_countries
    ]

    if is_foreign_view:
        # 查看他国：仅显示与观察者本人相关的条约/提案，其余外交关系不泄漏。
        agreements = [a for a in agreements if viewer in a.parties]
        proposals = [p for p in proposals if viewer == p.sender or viewer in p.recipients]

    cd["agreements"] = [a.model_dump() for a in agreements]
    cd["proposals"] = [p.model_dump() for p in proposals]
    cd["fronts"] = [clip_front(f, viewpoint, viewer) for f in fronts]

    return cd
