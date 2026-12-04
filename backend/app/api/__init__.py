
"""HTTP 与 SSE 路由（Step 9 完整实现）。

FastAPI 不可用时（沙盒无网环境）暗默迟迟导入，不防碍纯 Python 部分的导入和测试。
"""
from __future__ import annotations

try:
    from app.api.simulations import router as simulations_router
    from app.api.turns import router as turns_router
    from app.api.countries import router as countries_router
    from app.api.wars import router as wars_router
    from app.api.events import router as events_router
    from app.api.stream import router as stream_router
    from app.api.settings import router as settings_router
    from app.api.scenarios import router as scenarios_router
    from app.api.diagnostics import router as diagnostics_router
    from app.api.court import router as court_router
    from app.api.system import router as system_router
    _ROUTERS_AVAILABLE = True
except ImportError:
    _ROUTERS_AVAILABLE = False
    simulations_router = None  # type: ignore
    turns_router = None  # type: ignore
    countries_router = None  # type: ignore
    wars_router = None  # type: ignore
    events_router = None  # type: ignore
    stream_router = None  # type: ignore
    settings_router = None  # type: ignore
    scenarios_router = None  # type: ignore
    diagnostics_router = None  # type: ignore
    court_router = None  # type: ignore
    system_router = None  # type: ignore

__all__ = [
    "simulations_router",
    "turns_router",
    "countries_router",
    "wars_router",
    "events_router",
    "stream_router",
    "settings_router",
    "scenarios_router",
    "diagnostics_router",
    "court_router",
    "system_router",
    "_ROUTERS_AVAILABLE",
]
