"""场景模板只读接口（供前端“新建世界”面板作为起点模板使用）。

GET /api/scenarios            列出服务端内置场景（id / 名称 / 国家数 / 地区数）
GET /api/scenarios/{id}/yaml  返回原始 YAML 文本，前端可直接编辑后提交
"""
from __future__ import annotations

from pathlib import Path

import yaml
from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/scenarios", tags=["scenarios"])

_SCENARIO_DIRS = (
    Path(__file__).resolve().parents[3] / "scenarios",          # 项目根/scenarios
    Path(__file__).resolve().parents[1] / "scenarios",          # backend/app/scenarios
)


def _iter_files():
    seen: set[str] = set()
    for directory in _SCENARIO_DIRS:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.yaml")):
            if path.stem in seen:
                continue
            seen.add(path.stem)
            yield path


@router.get("")
def list_scenarios() -> list[dict]:
    out: list[dict] = []
    for path in _iter_files():
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        out.append(
            {
                "scenario_id": raw.get("scenario_id", path.stem),
                "file_id": path.stem,
                "name": raw.get("name") or path.stem,
                "description": raw.get("description") or "",
                "country_count": len(raw.get("countries") or []),
                "region_count": len(raw.get("regions") or []),
                "max_turns": raw.get("max_turns"),
                "random_seed": raw.get("random_seed"),
            }
        )
    return out


@router.get("/{file_id}/yaml")
def read_scenario_yaml(file_id: str) -> dict:
    for path in _iter_files():
        if path.stem == file_id:
            return {"file_id": file_id, "yaml": path.read_text(encoding="utf-8")}
    raise HTTPException(status_code=404, detail=f"scenario {file_id!r} not found")
