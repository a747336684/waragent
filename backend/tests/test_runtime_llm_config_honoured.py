# -*- coding: utf-8 -*-
"""Defect-GG 回归：前端（运行时）LLM 配置必须真的用于领袖决策调用。

契约依据：
- runtime_config 模块文档：「现在前端可以直接设置并测试 LLM 接入……每次推进回合都用最新配置构造 LlmGateway」
- app/api/turns.py::get_orchestrator 文档：「每次都按最新运行时 LLM 配置重建网关，使前端改完设置后立即生效」
- app/api/settings.py 开放 max_tokens（64-8192）与 temperature（0-2）给前端

后两个用例是反向保护：修复不得剥夺调用方显式指定参数的能力，
也不得把修复轮的低温（0.1）错误地换成领袖轮温度。
"""
from __future__ import annotations

import json
from pathlib import Path

from app.agents import runtime_config as rc
from app.agents.memories import MemoryStore
from app.domain.enums import SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.decision_service import (
    DEFAULT_REPAIR_TEMPERATURE,
    decide_for_country,
)
from app.scenarios.loader import load_scenario

SCENARIO = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"

GOOD = "<DECISION>\nMAIN_ACTION: HOLD\nTARGET: NONE\nPARAMETERS: commitment=NONE\n</DECISION>"
BAD = "\u9996\u8f6e\u6ca1\u6709\u51b3\u7b56\u5757"


def _make_world() -> WorldState:
    loaded = load_scenario(str(SCENARIO))
    sim = Simulation(
        id="sim-gg",
        scenario_id=loaded.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=50,
        random_seed=loaded.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, loaded.scenario)


def _capturing_transport(sent, replies):
    """拦下真实 HTTP payload，按顺序返回预设回复。"""

    def transport(method, url, headers, body, timeout):
        sent.append(json.loads(body.decode("utf-8")))
        text = replies[min(len(sent) - 1, len(replies) - 1)]
        payload = {
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
        return (200, {"content-type": "application/json"}, json.dumps(payload).encode("utf-8"))

    return transport


def _gateway_from_runtime(patch, sent, replies=(GOOD,)):
    """按运行时配置造网关（走 build_gateway 真实路径），并接入捕获型 transport。"""
    original_store = rc._STORE_PATH
    original_current = rc._current
    rc._STORE_PATH = Path("/tmp/waragent_test_runtime_llm_gg.json")
    if rc._STORE_PATH.exists():
        rc._STORE_PATH.unlink()
    rc._current = None
    try:
        # Defect-GG 用例只验证参数传播；§6.5 能力门控由 probe 用例另行覆盖。
        # 统一声明「兼容接口支持采样参数」，否则网关按最小能力假设省略 temperature/max_tokens。
        cfg = rc.update_runtime_config({"supports_sampling_params": True, **patch})
        gateway = rc.build_gateway()
        gateway._transport = _capturing_transport(sent, list(replies))
        return cfg, gateway
    finally:
        rc._STORE_PATH = original_store
        rc._current = original_current
        temp = Path("/tmp/waragent_test_runtime_llm_gg.json")
        if temp.exists():
            temp.unlink()


def _decide(gateway, world, **kwargs):
    return decide_for_country(
        world=world,
        country_id=sorted(world.countries.keys())[0],
        turn=1,
        memory_store=MemoryStore(),
        gateway=gateway,
        **kwargs,
    )


def test_leader_call_uses_runtime_max_tokens():
    world = _make_world()
    sent = []
    cfg, gateway = _gateway_from_runtime(
        {"max_tokens": 2000, "api_key": "k-live", "model": "m-live"}, sent
    )
    _decide(gateway, world)
    assert sent, "未发出任何 LLM 请求"
    assert cfg.max_tokens == 2000
    assert sent[0]["max_tokens"] == 2000, (
        "Defect-GG\uff1a前端设置的 max_tokens=%s 未生效\uff0c实际发出 %s"
        % (cfg.max_tokens, sent[0]["max_tokens"])
    )


def test_leader_call_uses_runtime_temperature():
    world = _make_world()
    sent = []
    cfg, gateway = _gateway_from_runtime(
        {"temperature": 0.2, "api_key": "k-live", "model": "m-live"}, sent
    )
    _decide(gateway, world)
    assert sent
    assert cfg.temperature == 0.2
    assert sent[0]["temperature"] == 0.2, (
        "Defect-GG\uff1a前端设置的 temperature=%s 未生效\uff0c实际发出 %s"
        % (cfg.temperature, sent[0]["temperature"])
    )


def test_runtime_model_is_used():
    world = _make_world()
    sent = []
    cfg, gateway = _gateway_from_runtime(
        {"model": "m-live", "api_key": "k-live"}, sent
    )
    _decide(gateway, world)
    assert sent
    assert sent[0]["model"] == cfg.model == "m-live"


def test_explicit_caller_override_still_wins():
    """反向保护：显式传参的能力不得被修复剥夺。"""
    world = _make_world()
    sent = []
    _cfg, gateway = _gateway_from_runtime(
        {"max_tokens": 2000, "temperature": 0.2, "api_key": "k", "model": "m"}, sent
    )
    _decide(gateway, world, leader_max_tokens=123, leader_temperature=1.9)
    assert sent
    assert sent[0]["max_tokens"] == 123
    assert sent[0]["temperature"] == 1.9


def test_repair_round_keeps_its_own_low_temperature():
    """反向保护：修复轮仍用低温，不得被领袖轮温度污染。"""
    world = _make_world()
    sent = []
    _cfg, gateway = _gateway_from_runtime(
        {"temperature": 0.2, "max_tokens": 2000, "api_key": "k", "model": "m"},
        sent,
        replies=(BAD, GOOD),
    )
    result = _decide(gateway, world)
    assert len(sent) == 2, "应发生首轮 + 修复轮两次调用，实际 %d" % len(sent)
    assert result.agent_call.repair_used is True
    assert sent[0]["temperature"] == 0.2
    assert sent[1]["temperature"] == DEFAULT_REPAIR_TEMPERATURE


def test_documented_default_constants_still_exist():
    """修复轮仍保留文档化回退值（领袖轮已改为 None = 沿用网关配置）。"""
    assert DEFAULT_REPAIR_TEMPERATURE == 0.1
