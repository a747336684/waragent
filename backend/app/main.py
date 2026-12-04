
"""WarAgent 后端 FastAPI 入口（Step 9 完整实现）。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.config import get_settings
from app.api._deps import init_db
from app.api import (
    simulations_router,
    turns_router,
    countries_router,
    wars_router,
    events_router,
    stream_router,
    settings_router,
    scenarios_router,
    diagnostics_router,
    court_router,
    system_router,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: 初始化 DB。Shutdown: 出公共资源。"""
    settings = get_settings()
    db_path = settings.database_url.replace("sqlite:///", "")
    init_db(db_path)
    yield
    # No explicit close needed for sqlite3 in this use case.


app = FastAPI(
    title="WarAgent Backend",
    version=__version__,
    description="WarAgent v0.1 多国回合制战略模拟器 · 施工步骤 9",
    lifespan=lifespan,
)

# 允许 Vite 前端和 Swagger UI 发起跨域预检及 API 请求。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5180", "http://localhost:5180"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health", tags=["system"])
def health() -> dict[str, object]:
    """健康检查。"""
    _ = get_settings()
    return {"status": "ok", "version": __version__, "step": 9}


# Mount all routers
for _router in [
    simulations_router,
    turns_router,
    countries_router,
    wars_router,
    events_router,
    stream_router,
    settings_router,
    scenarios_router,
    diagnostics_router,
    court_router,
    system_router,
]:
    app.include_router(_router)
