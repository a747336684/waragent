"""诊断导出的纯分类逻辑（不依赖 FastAPI，便于完整离线回归）。"""
from __future__ import annotations

from typing import Any, Mapping


def diagnostic_flags(call: Mapping[str, Any]) -> tuple[bool, bool]:
    """返回 ``(是否异常记录, 本调用是否拥有降级命令)``。

    五席同国同回合共享一份冻结命令。旧导出把这份命令挂到四位已成功大臣上，
    然后仅因君主命令是 HOLD/DEGRADED 就把四条干净的 COMPLETED 奏报也计成异常。
    冻结命令只属于君主调用；兼容模式没有 ``seat``，其单领袖调用也属于命令所有者。
    """
    seat = call.get("seat")
    owns_command = seat in (None, "MONARCH")
    command = call.get("frozen_command") or {}
    degraded_command = owns_command and bool(command.get("degraded"))
    parse_errors = call.get("parse_errors") or []
    status = call.get("status")
    validation_code = call.get("validation_code") or ""
    repair_used = bool(call.get("repair_used"))
    is_problem = (
        status != "COMPLETED"
        or bool(parse_errors)
        or bool(validation_code)
        or repair_used
        or degraded_command
    )
    return is_problem, degraded_command


__all__ = ["diagnostic_flags"]
