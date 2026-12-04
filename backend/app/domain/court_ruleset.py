"""朝廷层读取规则包槽位的唯一入口（Commit B1）。

冻结契约 §4.3：文明层的 feature flag 就是 ``world.ruleset_id``，为空即整层不开。
冻结契约 §5.1 / §5.5：两个上限都是**规则包槽位**，不得写成代码里的魔术数字：

- ``max_blockade_targets_listed`` 写在 ``world.yaml``（A 独占），已是 ``Ruleset`` 的一等字段；
  现在 ``classical`` 里它还是 ``~``。
- ``max_proposed_works_per_turn`` 属朝廷旋钮，因此落在 B 自己的 ``policy.yaml``
  （``Ruleset.policy`` 对 A 是不透明 dict）；那个文件要到 B3 才交付。

【自行决断 D-162】本模块是朝廷层**唯一**读规则包的地方，按 ``ruleset_id`` 缓存，
并且**加载失败不抛异常**，只退回缺省值。理由：这两个槽位只影响**提示词里列几项**，
一个没写完的规则包不应让整个朝廷波直接死掉；这不是「伪造事实」，而是列表长度上限。

【自行决断 D-163 / D-164】两个缺省值均取 ``3``：内政一回合最多三项营造（与军务三组
建议、派系三段同一量级，且与 ``priority`` 的 1–3 一一对应）；封锁目标最多列三条
（``LEGAL_ACTIONS`` 段硬墙 1500 token，现已占 613）。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from app.domain.ruleset import Ruleset, RulesetError, load_ruleset_by_id

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.world import WorldState

DEFAULT_MAX_PROPOSED_WORKS_PER_TURN: int = 3
DEFAULT_MAX_BLOCKADE_TARGETS_LISTED: int = 3

# ``Ruleset.policy`` 里的槽位键名（B3 交付 ``policy.yaml`` 时照此写）。
MAX_PROPOSED_WORKS_SLOT: str = "max_proposed_works_per_turn"

_RULESET_CACHE: dict[str, Ruleset | None] = {}


def civ_enabled(world: "WorldState") -> bool:
    """文明层是否开启。唯一判据是 ``world.ruleset_id`` 非空（契约 §4.3）。"""
    return bool(getattr(world, "ruleset_id", "") or "")


def court_ruleset(world: "WorldState") -> Ruleset | None:
    """返回本局规则包；文明层未开或加载失败时返回 ``None``。"""
    ruleset_id = getattr(world, "ruleset_id", "") or ""
    if not ruleset_id:
        return None
    if ruleset_id not in _RULESET_CACHE:
        try:
            _RULESET_CACHE[ruleset_id] = load_ruleset_by_id(ruleset_id)
        except (RulesetError, OSError):
            _RULESET_CACHE[ruleset_id] = None
    return _RULESET_CACHE[ruleset_id]


def clear_court_ruleset_cache() -> None:
    """清空规则包缓存（测试用：一个进程里可能跑多个规则包）。"""
    _RULESET_CACHE.clear()


def _positive_int(raw: object, default: int) -> int:
    try:
        value = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(0, value)


def max_proposed_works_per_turn(world: "WorldState") -> int:
    """内政一回合最多可提请几项营造（契约 §5.1）。文明层未开时为 ``0``。"""
    if not civ_enabled(world):
        return 0
    ruleset = court_ruleset(world)
    if ruleset is None:
        return DEFAULT_MAX_PROPOSED_WORKS_PER_TURN
    return _positive_int(
        ruleset.policy.get(MAX_PROPOSED_WORKS_SLOT),
        DEFAULT_MAX_PROPOSED_WORKS_PER_TURN,
    )


def max_blockade_targets_listed(world: "WorldState") -> int:
    """封锁目标清单最多列几条（契约 §5.5）。文明层未开时为 ``0``。"""
    if not civ_enabled(world):
        return 0
    ruleset = court_ruleset(world)
    if ruleset is None:
        return DEFAULT_MAX_BLOCKADE_TARGETS_LISTED
    return _positive_int(
        ruleset.max_blockade_targets_listed,
        DEFAULT_MAX_BLOCKADE_TARGETS_LISTED,
    )


__all__ = [
    "DEFAULT_MAX_BLOCKADE_TARGETS_LISTED",
    "DEFAULT_MAX_PROPOSED_WORKS_PER_TURN",
    "MAX_PROPOSED_WORKS_SLOT",
    "civ_enabled",
    "clear_court_ruleset_cache",
    "court_ruleset",
    "max_blockade_targets_listed",
    "max_proposed_works_per_turn",
]
