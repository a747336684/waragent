"""WorldState 快照序列化与反序列化。

Snapshot.payload_json 为本模块 :func:`dump_world` 的输出；:func:`load_world` 恢复为 WorldState。
本模块不直接往 DB 写入；由 SnapshotRepo 写入。

施工文档 §13.4：旧快照缺朝廷字段时必须仍可反序列化，并以兼容模式运行。
本模块只在「读入内存」这一步补默认值，绝不回写历史快照 JSON。
"""
from __future__ import annotations

import json
from typing import Any, Final

from app.domain.world import WorldState


class SnapshotFormatError(ValueError):
    """快照 payload_json 不是一个合法的 JSON 对象。

    继承 ValueError，使既有的 ``pytest.raises(ValueError)`` 与调用方异常处理仍然生效。
    """


# §13.4 明列的三个回填字段。键名与 WorldState 字段一一对应。
# court_enabled / court_constants 不在此列：§13.4 未要求回填，且 Pydantic 默认值
# （False / None）已经是正确的兼容模式语义（§17.1）。
_LEGACY_COURT_DEFAULTS: Final[dict[str, Any]] = {
    "courts": {},
    "deferred_domestic_effects": [],
    "court_schema_version": 0,
}


# —— v2.0 第二步（冻结契约 §4.2）：十一个新容器的旧快照回填值。
#
# 为何另立一个字典而不往 ``_LEGACY_COURT_DEFAULTS`` 里加：
# ``is_legacy_snapshot()`` 是拿那个字典的键集去判「这份快照是否早于五席朝廷」的。
# 若把本步的新键掘进去，所有**朝廷时代的**快照会因为缺这十一个新键而突然被
# 判为 legacy——那个函数的语义与依赖它的兼容模式分支会一起错位。
# 两代兼容是两件事：本字典只用于 ``load_world`` 的回填，不参与任何判定。
#
# 又：``WorldState`` 这十一个字段本身都有默认值，pydantic 本就能补。显式写出来是
# 为了把「旧快照该长什么样」变成一张可读、可测的清单，而不是散在模型声明里的隐含知识；
# 将来哪个字段改了默认值，这里会立即与它对不上。
_LEGACY_CIV_DEFAULTS: Final[dict[str, Any]] = {
    # 三个标量：ruleset_id 为空字符串即「本步全部关闭」，旧存档回来就是这个意思。
    "ruleset_id": "",
    "world_schema_version": 0,
    "turn_span_years": 1.0,
    # 世界层五个容器
    "cell_state": {},
    "works_queue": {},
    "trade_routes": [],
    "blockades": {},
    "civ_allocation": {},
    # 朝廷层三个容器（B 写入，A 只负责让它们在快照里落得下、读得回）
    "country_tech": {},
    "country_policy": {},
    "relation_ledger": {},
    # D-215 / D-218；均有界且缺省为空，旧快照可直接恢复。
    "reign_goal_results": {},
    "modifier_clamp_events": [],
}


def dump_world(w: WorldState) -> str:
    """以紧凑 JSON 序列化为字符串（契约 3.1.7 Snapshot.payload_json）。

    输入：完整 WorldState。
    输出：JSON 字符串。
    异常：pydantic 序列化错误向上抛出，不吞掉。
    """
    return w.model_dump_json()


def _decode(payload_json: str) -> dict[str, Any]:
    """把快照字符串解为 dict，并把格式错误转为可读的 SnapshotFormatError。"""
    try:
        data = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise SnapshotFormatError(
            f"snapshot payload_json is not valid JSON: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise SnapshotFormatError(
            "snapshot payload_json must decode to a JSON object, got "
            f"{type(data).__name__}"
        )
    return data


def is_legacy_snapshot(payload_json: str) -> bool:
    """判断一份快照是否早于五席朝廷（施工文档 §13.4）。

    输入：快照 payload_json。
    输出：缺少任一朝廷字段则为 True。
    异常：SnapshotFormatError（JSON 非法或不是对象）。
    """
    data = _decode(payload_json)
    return any(key not in data for key in _LEGACY_COURT_DEFAULTS)


def load_world(payload_json: str) -> WorldState:
    """从快照 payload_json 反序列化回完整 WorldState（带完整校验）。

    施工文档 §13.4：识别旧 payload 并补 ``courts={}``、
    ``deferred_domestic_effects=[]``、``court_schema_version=0``；
    只在内存中补，历史快照 JSON 原样保留，不做就地改写。

    v2.0 第二步（契约 §4.2）：同时回填世界层与朝廷层的十一个新容器，
    使第十一步（Step 11）及之前的快照仍可直接读入；``ruleset_id`` 补为空字符串，
    即旧存档一律以「本步全部关闭」的语义恢复（§4.3）。

    输入：快照 payload_json。
    输出：WorldState。
    异常：SnapshotFormatError（JSON 非法）；pydantic ValidationError（字段不合法）。
    """
    data = _decode(payload_json)
    # 两代兼容各走自己的清单（为何不合并，见 ``_LEGACY_CIV_DEFAULTS`` 上方注释）。
    for defaults in (_LEGACY_COURT_DEFAULTS, _LEGACY_CIV_DEFAULTS):
        for key, default in defaults.items():
            if key not in data:
                # 每次取一份新的可变默认值，避免多次加载共享同一个 dict / list。
                data[key] = json.loads(json.dumps(default))
    world = WorldState.model_validate(data)
    # 规则包开启且格子还空：前端新局或半成品存档。旧存档 ruleset_id==""，不铺格，
    # 以免下一次 dump 多出一份 cell_state、打破字节级回归。
    if (world.ruleset_id or "") and not world.cell_state:
        from app.domain.civ import note_override, seed_cell_state

        warns = seed_cell_state(world)
        if warns:
            note_override(warns)
    return world


__all__ = [
    "SnapshotFormatError",
    "dump_world",
    "is_legacy_snapshot",
    "load_world",
]
