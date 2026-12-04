"""WarAgent 后端全局配置（Pydantic Settings，带堆陂回退）。

优先使用 `pydantic_settings.BaseSettings`；若环境未安装该包（沙盒无网时）则回退到
纯 `pydantic.BaseModel` + 手动从 `os.environ` 进行大小写不敏感加载，保证
`get_settings()` 在两种依赖形态下行为一致。
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

# uvicorn 通常在 backend/ 下启动，而 .env 位于项目根目录。只写 env_file=".env" 会
# 相对 CWD 解析而读不到根目录配置，导致悄悄回落到默认兼容接口地址（127.0.0.1:8080），
# 于是 DECISION 阶段每国都传输失败并降级为 HOLD —— 表现为“没调用 LLM 就跳到下一回合”。
_APP_DIR = Path(__file__).resolve().parent          # backend/app
_BACKEND_DIR = _APP_DIR.parent                       # backend
_PROJECT_ROOT = _BACKEND_DIR.parent                  # 项目根
_ENV_FILES = (
    str(_PROJECT_ROOT / ".env"),
    str(_BACKEND_DIR / ".env"),
    ".env",
)

from pydantic import Field, HttpUrl, field_validator

try:
    from pydantic_settings import BaseSettings, SettingsConfigDict  # type: ignore

    _HAVE_PYDANTIC_SETTINGS = True
except Exception:  # pragma: no cover - 完全依赖环境
    from pydantic import BaseModel as _PydanticBase

    _HAVE_PYDANTIC_SETTINGS = False

    class BaseSettings(_PydanticBase):  # type: ignore[no-redef]
        """只读回退实现：从 os.environ 重新映射，大小写不敏感。"""

        def __init__(self, **data):
            merged = dict(data)
            # 将环境变量以字段名（小写/大写）医盖注入 data
            fields = getattr(self, "model_fields", {})
            for fname in fields:
                if fname in merged:
                    continue
                for candidate in (fname, fname.upper()):
                    if candidate in os.environ:
                        merged[fname] = os.environ[candidate]
                        break
            super().__init__(**merged)

    def SettingsConfigDict(**kwargs):  # type: ignore[no-redef]
        return {}


class Settings(BaseSettings):
    """从 .env / 环境变量加载的配置。使用 :func:`get_settings` 获得单例。"""

    if _HAVE_PYDANTIC_SETTINGS:
        model_config = SettingsConfigDict(
            env_file=_ENV_FILES,
            env_file_encoding="utf-8",
            extra="ignore",
            case_sensitive=False,
        )

    # LLM 网关
    llm_base_url: HttpUrl = Field(default=HttpUrl("http://127.0.0.1:8080/v1"))
    llm_api_key: str = Field(default="changeme")
    llm_model_leader: str = Field(default="gpt-5.4")
    llm_model_repair: str = Field(default="gpt-5.4")
    llm_model_narrator: str = Field(default="gpt-5.4")

    # 温度
    llm_leader_temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    llm_repair_temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    llm_narrator_temperature: float = Field(default=0.4, ge=0.0, le=2.0)

    # 并发与超时
    llm_timeout_seconds: float = Field(default=120.0, gt=0.0)
    llm_transport_retries: int = Field(default=2, ge=0)
    # 注意：不能用 Literal[0, 1]。.env 里的值全是字符串，Literal 不做强制转换，
    # 会在启动时报 "Input should be 0 or 1 [input_value='1', input_type=str]"。
    # 改用 int + 边界约束，语义完全一致（仅允许 0 或 1）。
    llm_semantic_repair_attempts: int = Field(default=1, ge=0, le=1)
    llm_per_country_concurrency: int = Field(default=1, ge=1)
    llm_global_concurrency: int = Field(default=4, ge=1)
    # §7.2：五席朝议模式。默认关闭，保持 v1.46 单领袖链路不变；
    # 开启后 llm_per_country_concurrency 不得小于 2（由 runtime_config 校验）。
    llm_court_mode: bool = Field(default=False)

    # 服务
    api_host: str = Field(default="127.0.0.1")
    api_port: int = Field(default=8000, ge=1, le=65535)
    database_url: str = Field(default="sqlite:///./waragent.db")

    @field_validator("llm_api_key")
    @classmethod
    def _reject_empty_key(cls, v: str) -> str:
        if v is None or str(v).strip() == "":
            raise ValueError("llm_api_key 不得为空。")
        return v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
