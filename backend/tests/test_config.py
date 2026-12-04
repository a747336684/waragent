"""配置加载与校验测试（施工步骤 1）。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings


def test_settings_default_values_are_current_operational_defaults() -> None:
    """默认值应与当前运行策略一致。"""
    s = get_settings()
    assert s.llm_semantic_repair_attempts in (0, 1)
    assert s.llm_transport_retries == 2
    assert s.llm_per_country_concurrency == 1
    assert s.llm_global_concurrency == 4
    assert s.llm_timeout_seconds == 120.0
    assert s.llm_leader_temperature == pytest.approx(0.7)
    assert s.llm_repair_temperature == pytest.approx(0.1)
    assert s.llm_narrator_temperature == pytest.approx(0.4)


def test_settings_reject_empty_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """空 API Key 必须报错，避免静默启动。"""
    monkeypatch.setenv("LLM_API_KEY", "")
    with pytest.raises(ValidationError):
        Settings()


def test_settings_reject_bad_port(monkeypatch: pytest.MonkeyPatch) -> None:
    """非法端口必须报错。"""
    monkeypatch.setenv("API_PORT", "99999")
    with pytest.raises(ValidationError):
        Settings()
