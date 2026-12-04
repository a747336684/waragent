"""§15.1 模型探测：/models 响应形态容错、失败不阻断、结果可缓存。"""
from __future__ import annotations

import json

import pytest

import app.agents.runtime_config as rc
from app.agents.errors import LlmConfigError, LlmTransportError
from app.agents.llm_gateway import LlmConfig, LlmGateway, extract_model_ids
from app.agents.runtime_config import LlmRuntimeConfig, probe_models


def _gateway(status: int, body: bytes) -> LlmGateway:
    def transport(method, url, headers, payload, timeout):
        assert method == "GET"
        assert url.endswith("/models")
        return status, {}, body

    return LlmGateway(LlmConfig(base_url="http://x/v1", api_key="k", model="m"),
                      transport=transport)


# --- extract_model_ids：形态容错 ---------------------------------------

def test_openai_standard_shape() -> None:
    assert extract_model_ids({"data": [{"id": "a"}, {"id": "b"}]}) == ["a", "b"]


def test_models_and_result_keys_are_accepted() -> None:
    assert extract_model_ids({"models": [{"id": "a"}]}) == ["a"]
    assert extract_model_ids({"result": [{"id": "z"}]}) == ["z"]


def test_bare_list_and_plain_strings() -> None:
    assert extract_model_ids(["a", "b"]) == ["a", "b"]
    assert extract_model_ids({"data": ["a", {"id": "b"}]}) == ["a", "b"]


def test_name_and_model_key_fallback() -> None:
    assert extract_model_ids({"data": [{"name": "n1"}, {"model": "m1"}]}) == ["n1", "m1"]


def test_dedup_preserves_first_seen_order() -> None:
    assert extract_model_ids(["b", "a", "b", " a "]) == ["b", "a"]


def test_unknown_shape_raises_transport_error() -> None:
    with pytest.raises(LlmTransportError):
        extract_model_ids("not-a-list")


def test_unrecognised_dict_yields_empty_list() -> None:
    assert extract_model_ids({"object": "list"}) == []


# --- selfcheck_models --------------------------------------------------

def test_selfcheck_models_parses_success() -> None:
    body = json.dumps({"data": [{"id": "gpt-5.4"}]}).encode("utf-8")
    assert _gateway(200, body).selfcheck_models() == ["gpt-5.4"]


def test_selfcheck_models_non_2xx_raises_config_error() -> None:
    with pytest.raises(LlmConfigError):
        _gateway(404, b"Not Found").selfcheck_models()


def test_selfcheck_models_bad_json_raises_transport_error() -> None:
    with pytest.raises(LlmTransportError):
        _gateway(200, b"<html>").selfcheck_models()


# --- probe_models：失败绝不抛出 ----------------------------------------

class _FakeGateway:
    def __init__(self, result=None, error=None):
        self._result = result
        self._error = error

    def selfcheck_models(self):
        if self._error is not None:
            raise self._error
        return self._result


def _install(**over) -> LlmRuntimeConfig:
    cfg = LlmRuntimeConfig(base_url="http://127.0.0.1:8080/v1", api_key="k",
                           model="gpt-5.4", **over)
    rc._current = cfg
    return cfg


def test_probe_models_survives_a_404_proxy_and_keeps_the_cache(monkeypatch) -> None:
    _install(discovered_models=["cached-1"])
    monkeypatch.setattr(
        rc, "_probe_gateway",
        lambda cfg, **kw: _FakeGateway(error=LlmConfigError("/models 返回 404: x")),
    )
    out = probe_models()
    assert out["ok"] is False
    assert out["models"] == ["cached-1"], "探测失败时应回落到上次缓存"
    assert out["cached"] is True
    assert out["hint"], "必须给出可操作提示而不是空错误"


def test_probe_models_success_caches_the_list(monkeypatch) -> None:
    _install()
    monkeypatch.setattr(rc, "_probe_gateway",
                        lambda cfg, **kw: _FakeGateway(result=["m1", "m2"]))
    saved: dict = {}
    monkeypatch.setattr(rc, "update_runtime_config",
                        lambda patch: saved.update(patch))
    out = probe_models()
    assert out["ok"] is True and out["models"] == ["m1", "m2"] and out["count"] == 2
    assert saved["discovered_models"] == ["m1", "m2"]
    assert saved["models_probed_at"], "成功探测必须记录时间戳（§15.1）"


def test_probe_models_empty_but_reachable_gives_a_hint(monkeypatch) -> None:
    _install()
    monkeypatch.setattr(rc, "_probe_gateway", lambda cfg, **kw: _FakeGateway(result=[]))
    monkeypatch.setattr(rc, "update_runtime_config", lambda patch: None)
    out = probe_models()
    assert out["ok"] is True and out["models"] == []
    assert "手填" in out["hint"]
