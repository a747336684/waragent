"""pytest 共享 fixture。

为健康检查与配置测试提供确定性环境变量，避免依赖开发机 .env。
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """确保测试不受开发机 .env 影响。"""
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:8080/v1")
    # 清除 lru_cache，保证每个测试重新加载配置
    from app.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# 应用运行时真正加载的默认场景文件。
DEFAULT_SCENARIO_PATH = (
    Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"
)


@pytest.fixture(scope="module")
def default_raw() -> dict:
    """默认场景的原始 dict。

    放在 conftest 里，是因为 test_api.py 与 test_scenario_loader.py 都需要它，
    而 pytest 的模块内 fixture 不会跳模块共享。
    """
    return yaml.safe_load(DEFAULT_SCENARIO_PATH.read_text(encoding="utf-8"))
