"""运行时 LLM 设置与连通性自检接口（供前端“世界创建 / LLM 接入”面板使用）。

GET  /api/settings/llm       当前生效配置（不回传完整 API Key）
PUT  /api/settings/llm       部分更新运行时配置
POST /api/settings/llm/test  真实发一次 chat/completions 探测，如实返回错误
GET  /api/settings/llm/models  上次探测缓存的模型列表（不发请求）
POST /api/settings/llm/models  真实请求 GET {base_url}/models 探测可选模型
POST /api/settings/llm/preview-assignment  预览“各国随机分配模型”的结果
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.agents.runtime_config import (
    assign_country_models,
    get_runtime_config,
    probe_llm,
    probe_models,
    update_runtime_config,
)

router = APIRouter(prefix="/api/settings", tags=["settings"])


class LlmSettingsPatch(BaseModel):
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None
    temperature: Optional[float] = Field(default=None, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(default=None, ge=64, le=8192)
    timeout_seconds: Optional[float] = Field(default=None, gt=0.0, le=600.0)
    transport_retries: Optional[int] = Field(default=None, ge=0, le=5)
    global_concurrency: Optional[int] = Field(default=None, ge=1, le=32)
    per_country_concurrency: Optional[int] = Field(default=None, ge=1, le=8)
    enabled: Optional[bool] = None
    # §7.2：五席朝议模式。开启时 per_country_concurrency 必须 >= 2，
    # 否则本接口返回 422 并说明原因（不静默修正、不静默忽略）。
    court_mode: Optional[bool] = None
    # §6.5：兼容接口能力开关（可由 /llm/test 自动探测回写，也允许前端手动覆盖）。
    supports_system_role: Optional[bool] = None
    supports_sampling_params: Optional[bool] = None
    # §6.6 各国模型分配。model_pool 为可供随机发牌的模型名列表；
    # country_models 为手工钉选（优先于随机）。
    model_pool: Optional[list[str]] = None
    model_assignment_mode: Optional[Literal["fixed", "random"]] = None
    country_models: Optional[dict[str, str]] = None


@router.get("/llm")
def read_llm_settings() -> dict:
    return get_runtime_config().to_public_dict()


@router.put("/llm")
def write_llm_settings(body: LlmSettingsPatch) -> dict:
    """部分更新运行时 LLM 配置。

    Raises:
        HTTPException: 422，当朝廷模式与单国并发组合非法时（§7.2）。
            错误体含具体数值与下限，不做静默回正。
    """
    try:
        cfg = update_runtime_config(body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return cfg.to_public_dict()


@router.post("/llm/test")
def test_llm_settings() -> dict:
    return probe_llm()


@router.get("/llm/models")
def read_llm_models() -> dict:
    """返回上次探测缓存的模型列表，不发任何外部请求。

    初始化页面打开时直接用它渲染下拉框，避免每次进页都打一次兼容接口。
    """
    cfg = get_runtime_config()
    return {
        "ok": True,
        "models": list(cfg.discovered_models),
        "count": len(cfg.discovered_models),
        "base_url": cfg.base_url,
        "probed_at": cfg.models_probed_at,
        "cached": True,
    }


@router.post("/llm/models")
def probe_llm_models() -> dict:
    """真实探测 GET {base_url}/models（§15.1）。

    探测失败仍返回 200 + ``ok=false``：兼容接口不实现 /models 是常见情况，
    属于“拿不到候选”而不是“服务出错”，此时手填模型名仍可正常开局。
    """
    return probe_models()


class AssignmentPreviewRequest(BaseModel):
    country_ids: list[str]
    seed: Optional[int] = None


@router.post("/llm/preview-assignment")
def preview_model_assignment(body: AssignmentPreviewRequest) -> dict:
    """不落盘、不发请求，只返回当前配置下每个国家会用哪个模型。

    前端在开局前展示分配表，避免“跑完一局才发现全部国家用了同一个模型”。
    """
    cfg = get_runtime_config()
    assignment = assign_country_models(body.country_ids, seed=body.seed)
    counts: dict[str, int] = {}
    for model in assignment.values():
        counts[model] = counts.get(model, 0) + 1
    return {
        "mode": cfg.model_assignment_mode,
        "model_pool": list(cfg.model_pool),
        "seed": body.seed,
        "assignment": assignment,
        "counts": counts,
    }
