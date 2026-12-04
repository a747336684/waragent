
"""Step 9 + Step 12: POST /api/simulations/{id}/turns/advance.

Step 12 集成补齐：
- get_orchestrator() 现从 Settings 构造真实 LlmGateway，使 DECISION 阶段能调用真实 Agent 决策管线。
- advance_turn 现要求 simulation.status == RUNNING，否则 409（补上“暂停应阻止推进”的缺口）。
- 新增 GET .../turns/call-estimate 事前预估调用次数。
"""
from __future__ import annotations

try:
    from fastapi import APIRouter, HTTPException
except ImportError:  # pragma: no cover
    raise

import logging

from pydantic import BaseModel, Field

from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.agents.runtime_config import build_gateway, get_runtime_config
from app.config import get_settings
from app.domain.enums import SimulationStatus
from app.engine.turn_orchestrator import TurnOrchestrator
from app.engine.errors import TurnAlreadyRunning, TurnConflict, TurnTransactionError
from app.api._deps import get_db
from app.api._sse import get_broadcaster

router = APIRouter(prefix="/api/simulations", tags=["turns"])

_orchestrators: dict[str, TurnOrchestrator] = {}


def _build_gateway_from_settings() -> LlmGateway:
    s = get_settings()
    cfg = LlmConfig(
        base_url=str(s.llm_base_url),
        api_key=s.llm_api_key,
        model=s.llm_model_leader,
        temperature=s.llm_leader_temperature,
        timeout_seconds=s.llm_timeout_seconds,
        transport_retries=s.llm_transport_retries,
    )
    return LlmGateway(
        cfg,
        global_concurrency=s.llm_global_concurrency,
        per_country_concurrency=s.llm_per_country_concurrency,
    )


def get_orchestrator(sim_id: str) -> TurnOrchestrator:
    """每次都按最新运行时 LLM 配置重建网关，使前端改完设置后立即生效。

    已有的 orchestrator 实例保留（内含进程内记忆与锁），只更新其 gateway。
    """
    db = get_db()
    gateway = build_gateway()
    orch = _orchestrators.get(sim_id)
    if orch is None:
        # publisher 注入：使回合各阶段事件能通过 SSE 推送给前端（§11.28）。
        orch = TurnOrchestrator(
            db, gateway=gateway, publisher=get_broadcaster().publish
        )
        _orchestrators[sim_id] = orch
    else:
        orch._gateway = gateway  # noqa: SLF001 — 有意为之：热更新网关配置
    return orch


def _record_failure(sim_id: str, exc: BaseException) -> dict:
    """把回合失败现场存下来，供 /diagnostics/last-error 与 AI 回复导出一起排查。"""
    import traceback

    from app.api.diagnostics import record_turn_error

    payload = {
        "error_type": type(exc).__name__,
        "message": str(exc),
        "traceback": "".join(
            traceback.format_exception(type(exc), exc, exc.__traceback__)
        ),
    }
    record_turn_error(sim_id, payload)
    logging.getLogger("waragent.turns").exception("advance_turn failed for %s", sim_id)
    return payload


class AdvanceTurnRequest(BaseModel):
    expected_turn: int = Field(ge=0)
    idempotency_key: str = Field(min_length=1)


@router.post("/{sim_id}/turns/advance")
def advance_turn(sim_id: str, body: AdvanceTurnRequest):
    """POST /api/simulations/{id}/turns/advance -- idempotent turn advance."""
    from app.persistence.repositories import SimulationRepo
    db = get_db()
    with db.transaction() as tx:
        row = SimulationRepo.get(tx, sim_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"simulation {sim_id!r} not found")
    status = SimulationStatus(row["status"])
    if status != SimulationStatus.RUNNING:
        raise HTTPException(
            status_code=409,
            detail=f"simulation is {status.value}, not RUNNING; call /start first",
        )

    orch = get_orchestrator(sim_id)
    try:
        result = orch.advance(sim_id, body.expected_turn, body.idempotency_key)
    except TurnAlreadyRunning:
        raise HTTPException(status_code=423, detail="another turn is already running")
    except TurnConflict as exc:
        raise HTTPException(
            status_code=409,
            detail=f"expected_turn {exc.expected} does not match current_turn {exc.actual}",
        )
    except TurnTransactionError as exc:
        _record_failure(sim_id, exc)
        raise HTTPException(status_code=500, detail=f"TurnTransactionError: {exc}")
    except HTTPException:
        raise
    except Exception as exc:  # 不得吞掉：把真实异常与堆栈告知前端，否则只能看到笼统的 500。
        detail = _record_failure(sim_id, exc)
        raise HTTPException(
            status_code=500,
            detail={
                "error_type": detail["error_type"],
                "message": detail["message"],
                "hint": "完整堆栈见 GET /api/simulations/{sim_id}/diagnostics/last-error，"
                        "AI 原文见 GET /api/simulations/{sim_id}/agent-calls/export?format=text",
            },
        )

    payload = result.model_dump()
    cfg = get_runtime_config()
    payload["llm"] = {
        "enabled": cfg.enabled,
        "base_url": cfg.base_url,
        "model": cfg.model,
    }
    return payload


@router.get("/{sim_id}/turns/call-estimate")
def call_estimate(sim_id: str):
    """GET /api/simulations/{id}/turns/call-estimate -- 运行前预估剩余 LLM 调用次数。"""
    from app.persistence.repositories import SimulationRepo
    db = get_db()
    with db.transaction() as tx:
        row = SimulationRepo.get(tx, sim_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"simulation {sim_id!r} not found")
    orch = get_orchestrator(sim_id)
    try:
        return orch.estimate_call_budget(sim_id)
    except TurnTransactionError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
