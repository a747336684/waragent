"""v1.18：格级只读投影（GET /state 的 hex_grid）。

契约：
- GOD_VIEW 下 garrison 为真值。
- COUNTRY_VIEW 下本国实控格保留真值，他国格子只给 garrison_band（与 §11.25 档位词一致）。

这一层是前端“选中单个六边形格”的数据来源，不得泄露他国精确兵力。
"""

from app.api._projections import project_hex_cell
from app.domain.enums import Terrain, Viewpoint
from app.domain.hexgrid import HexCell


def _cell(q: int, r: int, controller: str, garrison: int) -> HexCell:
    return HexCell(
        q=q,
        r=r,
        region_id="reg1",
        owner_country_id=controller,
        controller_country_id=controller,
        terrain=Terrain.PLAINS,
        garrison=garrison,
    )


def test_god_view_keeps_exact_garrison() -> None:
    out = project_hex_cell(_cell(0, 0, "c1", 1200), Viewpoint.GOD_VIEW, None, 1000)
    assert out["garrison"] == 1200
    assert "garrison_band" not in out
    assert out["q"] == 0 and out["r"] == 0
    assert out["region_id"] == "reg1"


def test_country_view_keeps_own_cell_exact() -> None:
    out = project_hex_cell(_cell(1, 0, "c1", 800), Viewpoint.COUNTRY_VIEW, "c1", 1000)
    assert out["garrison"] == 800
    assert "garrison_band" not in out


def test_country_view_redacts_foreign_cell() -> None:
    out = project_hex_cell(_cell(2, 0, "c2", 2000), Viewpoint.COUNTRY_VIEW, "c1", 1000)
    assert "garrison" not in out
    assert out["garrison_band"]
    assert out["_country_view_redacted"] is True
    # 地形与归属是公开信息，不能一并抹掉，否则前端无法逐格渲染地形。
    assert out["terrain"]
    assert out["controller_country_id"] == "c2"
