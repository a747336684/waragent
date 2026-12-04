"""提示端与判官共享的即时动作成本判定。

这里不执行扣款，只回答“当前国库能否支付”。把公式放在单一模块可防止
``LEGAL_ACTIONS`` 宣告可用、随后判官又按另一套成本拒绝的契约漂移。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.domain.models import Region
    from app.domain.world import WorldState


def fortify_cost(world: "WorldState", region: "Region") -> float:
    """返回地区下一等级工事的即时金币成本。"""
    return world.military_constants.fortify_cost_base * (
        region.fortification_level + 1
    )


def can_afford_fortify(
    world: "WorldState", country_id: str, region: "Region"
) -> bool:
    """该国现在是否能完整支付目标地区下一等级工事。"""
    country = world.countries.get(country_id)
    return country is not None and country.treasury >= fortify_cost(world, region)


__all__ = ["can_afford_fortify", "fortify_cost"]
