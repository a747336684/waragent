"""LLM 网关适配：重试 / 超时 / 4xx / 日志脱敏 / 并发信号量（§11.5）。

仅依赖注入型 transport，不开启真实网络。
"""
from __future__ import annotations

import json
import threading
import time

import pytest

from app.agents.errors import LlmConfigError, LlmTimeout, LlmTransportError
from app.agents.llm_gateway import LlmConfig, LlmGateway, mask_headers


def _ok_body(text: str = "HELLO", usage: dict | None = None) -> bytes:
    body = {
        "choices": [{"message": {"role": "assistant", "content": text}}],
    }
    if usage is not None:
        body["usage"] = usage
    return json.dumps(body).encode("utf-8")


def test_success_returns_content_and_usage():
    calls = {"n": 0}

    def transport(method, url, headers, body, timeout):
        calls["n"] += 1
        assert method == "POST"
        assert url.endswith("/chat/completions")
        payload = json.loads(body)
        assert payload["model"] == "gpt-5.4"
        # §6.5：默认能力下只发一条 user 消息，且不带采样参数
        assert len(payload["messages"]) == 1
        assert payload["messages"][0]["role"] == "user"
        assert payload["messages"][0]["content"] == "sys\n\nuser"
        assert "temperature" not in payload
        assert "max_tokens" not in payload
        return 200, {}, _ok_body("OK", usage={
            "prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16,
        })

    gw = LlmGateway(LlmConfig(), transport=transport)
    r = gw.call(role="leader", system="sys", user="user", country_id="ast")
    assert r.text == "OK"
    assert r.prompt_tokens == 12 and r.completion_tokens == 4
    assert not r.usage_estimated
    assert calls["n"] == 1
    assert r.attempts == 1


def test_system_role_used_only_when_proxy_supports_it():
    """§6.5：探测到兼容接口支持后，才拆回 system + user 两条消息。"""
    seen = {}

    def transport(method, url, headers, body, timeout):
        seen["payload"] = json.loads(body)
        return 200, {}, _ok_body("OK")

    gw = LlmGateway(
        LlmConfig(supports_system_role=True, supports_sampling_params=True),
        transport=transport,
    )
    r = gw.call(role="leader", system="sys", user="user", country_id="ast",
                temperature=0.3, max_tokens=64)
    payload = seen["payload"]
    assert [m["role"] for m in payload["messages"]] == ["system", "user"]
    assert payload["temperature"] == 0.3 and payload["max_tokens"] == 64
    assert r.transport_profile == "system_plus_user"


def test_request_text_records_exactly_what_was_sent():
    """§6.5：AgentCall 需要能如实展示实际发送的请求全文。"""
    def transport(method, url, headers, body, timeout):
        return 200, {}, _ok_body("OK")

    gw = LlmGateway(LlmConfig(), transport=transport)
    r = gw.call(role="leader", system="ROLE段", user="正文", country_id="ast")
    assert r.request_text == "ROLE段\n\n正文"
    assert r.transport_profile == "plain_text_single_message"


def test_usage_missing_falls_back_to_local_estimate():
    def transport(method, url, headers, body, timeout):
        return 200, {}, _ok_body("漢字也能估算", usage=None)
    gw = LlmGateway(LlmConfig(), transport=transport)
    r = gw.call(role="leader", system="s", user="u", country_id="ast")
    assert r.usage_estimated
    assert r.prompt_tokens > 0 and r.completion_tokens > 0
    assert r.total_tokens == r.prompt_tokens + r.completion_tokens


def test_5xx_is_retried_twice_then_succeeds():
    seq: list[int] = []

    def transport(method, url, headers, body, timeout):
        seq.append(len(seq))
        if len(seq) < 3:
            return 502, {}, b"bad gateway"
        return 200, {}, _ok_body("AFTER RETRY")

    gw = LlmGateway(LlmConfig(transport_retries=2), transport=transport)
    r = gw.call(role="leader", system="s", user="u", country_id="ast")
    assert r.text == "AFTER RETRY"
    assert r.attempts == 3  # 初次 + 2 次重试


def test_5xx_exhausts_retries_raises_transport_error():
    def transport(method, url, headers, body, timeout):
        return 500, {}, b"boom"

    gw = LlmGateway(LlmConfig(transport_retries=2), transport=transport)
    with pytest.raises(LlmTransportError):
        gw.call(role="leader", system="s", user="u", country_id="ast")


def test_timeout_is_retried():
    seq: list[int] = []

    def transport(method, url, headers, body, timeout):
        seq.append(len(seq))
        if len(seq) < 3:
            raise LlmTimeout("read timed out")
        return 200, {}, _ok_body("LATE OK")

    gw = LlmGateway(LlmConfig(transport_retries=2), transport=transport)
    r = gw.call(role="leader", system="s", user="u", country_id="ast")
    assert r.text == "LATE OK"
    assert r.attempts == 3


def test_timeout_exhausts_retries_raises_timeout():
    def transport(method, url, headers, body, timeout):
        raise LlmTimeout("nope")

    gw = LlmGateway(LlmConfig(transport_retries=2), transport=transport)
    with pytest.raises(LlmTimeout):
        gw.call(role="leader", system="s", user="u", country_id="ast")


def test_4xx_is_not_retried_and_raises_config_error():
    calls = {"n": 0}

    def transport(method, url, headers, body, timeout):
        calls["n"] += 1
        return 401, {}, b"unauthorized"

    gw = LlmGateway(LlmConfig(transport_retries=2), transport=transport)
    with pytest.raises(LlmConfigError):
        gw.call(role="leader", system="s", user="u", country_id="ast")
    assert calls["n"] == 1


def test_authorization_header_is_masked_for_logs():
    hdrs = {"Content-Type": "application/json", "Authorization": "Bearer sk-secret"}
    masked = mask_headers(hdrs)
    assert masked["Authorization"] == "Bearer ***"
    assert masked["Content-Type"] == "application/json"
    # 不修改原字典
    assert hdrs["Authorization"] == "Bearer sk-secret"


def test_per_country_semaphore_serializes_same_country_calls():
    holds = {"in_flight": 0, "max": 0}
    lock = threading.Lock()

    def transport(method, url, headers, body, timeout):
        with lock:
            holds["in_flight"] += 1
            holds["max"] = max(holds["max"], holds["in_flight"])
        time.sleep(0.05)
        with lock:
            holds["in_flight"] -= 1
        return 200, {}, _ok_body()

    gw = LlmGateway(
        LlmConfig(),
        transport=transport,
        global_concurrency=8,
        per_country_concurrency=1,
    )

    def worker():
        gw.call(role="leader", system="s", user="u", country_id="ast")

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert holds["max"] == 1  # 单国串行


def test_global_semaphore_caps_total_concurrency():
    holds = {"in_flight": 0, "max": 0}
    lock = threading.Lock()

    def transport(method, url, headers, body, timeout):
        with lock:
            holds["in_flight"] += 1
            holds["max"] = max(holds["max"], holds["in_flight"])
        time.sleep(0.05)
        with lock:
            holds["in_flight"] -= 1
        return 200, {}, _ok_body()

    gw = LlmGateway(
        LlmConfig(),
        transport=transport,
        global_concurrency=2,
        per_country_concurrency=1,
    )
    threads = [
        threading.Thread(
            target=lambda cid=cid: gw.call(
                role="leader", system="s", user="u", country_id=cid
            )
        )
        for cid in ["ast", "bor", "cal", "dra", "ely", "fer"]
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert holds["max"] <= 2
