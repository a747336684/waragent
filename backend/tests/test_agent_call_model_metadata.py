"""AgentCall.model 元信息回归测试（缺陷 AA）。

背景：`app/api/diagnostics.py` 的语料导出（功能 A）把“模型名”列为必要元信息，
其目的就是“事后分析不同模型的性格”。但 `decision_service` 原先读取
`gateway._config`，而 `LlmGateway` 存的是公开属性 `self.config`，
导致 `AgentCall.model` 恒为空字符串，导出的 models 列表永远为空。

本文件锁定修复后的行为，并保留对旧属性名的兼容。
与 test_decision_service.py 保持一致：仅用注入型 stub 传输，不开真实网络。
"""
from __future__ import annotations

import json
import os

from app.agents.errors import LlmTimeout
from app.agents.llm_gateway import LlmConfig, LlmGateway, LlmResult
from app.agents.memories import MemoryStore
from app.domain.enums import AgentCallStatus, SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.decision_service import decide_all_countries, decide_for_country
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)

GOOD = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"
BAD = "没有决策块"

MODEL_NAME = "qwen2.5-72b-instruct"


def _world() -> WorldState:
    lr = load_scenario(SCENARIO)
    sim = Simulation(
        id="s",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _country_ids(world: WorldState) -> list[str]:
    return sorted(world.countries.keys())


def _ok_transport(method, url, headers, body, timeout):
    resp = {
        "choices": [{"message": {"content": GOOD}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
    }
    return 200, {}, json.dumps(resp).encode("utf-8")


class _bad_then_good:
    def __init__(self):
        self.n = 0

    def __call__(self, method, url, headers, body, timeout):
        self.n += 1
        text = BAD if self.n == 1 else GOOD
        resp = {"choices": [{"message": {"content": text}}]}
        return 200, {}, json.dumps(resp).encode("utf-8")


class _LegacyPrivateConfigGateway:
    """只有私有 _config 的网关替身，用于验证向后兼容分支。"""

    def __init__(self, model: str):
        self._config = LlmConfig(model=model)

    def call(self, *, role, system, user, country_id="__global__",
             temperature=None, max_tokens=None) -> LlmResult:
        return LlmResult(
            text=GOOD,
            prompt_tokens=11,
            completion_tokens=4,
            total_tokens=15,
            latency_ms=9,
        )


# ---------------------------------------------------------------- 缺陷 AA 正面锁定

def test_llm_gateway_exposes_config_as_public_attribute():
    """锁定网关的属性名事实：是 config，不是 _config。"""
    gw = LlmGateway(LlmConfig(model=MODEL_NAME))
    assert hasattr(gw, "config")
    assert gw.config.model == MODEL_NAME
    # 旧代码读的名字确实不存在——这就是缺陷 AA 的根因。
    assert not hasattr(gw, "_config")


def test_agent_call_records_model_name_on_success():
    """缺陷 AA 直接回归：修复前这里恒为 ""。"""
    world = _world()
    gw = LlmGateway(LlmConfig(model=MODEL_NAME), transport=_ok_transport)
    cid = _country_ids(world)[0]
    result = decide_for_country(
        world=world, country_id=cid, turn=1,
        memory_store=MemoryStore(), gateway=gw,
    )
    assert result.agent_call.status is AgentCallStatus.COMPLETED
    assert result.agent_call.model == MODEL_NAME
    assert result.agent_call.model != ""


def test_model_name_recorded_together_with_other_export_metadata():
    """语料导出所需的元信息应同时就绪，不能只差模型名。"""
    world = _world()
    gw = LlmGateway(LlmConfig(model=MODEL_NAME), transport=_ok_transport)
    cid = _country_ids(world)[0]
    ac = decide_for_country(
        world=world, country_id=cid, turn=1,
        memory_store=MemoryStore(), gateway=gw,
    ).agent_call
    assert ac.model == MODEL_NAME
    # §6.5：线上按单消息投递，prompt_system 恒为空是如实的线上记录；
    # 语料导出所需的投递画像必须非空。
    assert ac.transport_profile.strip() != ""
    assert ac.prompt_user.strip() != ""
    assert ac.raw_response.strip() != ""
    assert ac.prompt_tokens > 0
    assert ac.completion_tokens > 0


def test_model_name_recorded_on_repair_path():
    """修复轮也属于同一个模型的语料，模型名不能丢。"""
    world = _world()
    transport = _bad_then_good()
    gw = LlmGateway(LlmConfig(model=MODEL_NAME), transport=transport)
    cid = _country_ids(world)[0]
    ac = decide_for_country(
        world=world, country_id=cid, turn=1,
        memory_store=MemoryStore(), gateway=gw,
    ).agent_call
    assert transport.n == 2
    assert ac.repair_used is True
    assert ac.model == MODEL_NAME


def test_model_name_recorded_for_every_country():
    world = _world()
    gw = LlmGateway(LlmConfig(model=MODEL_NAME), transport=_ok_transport)
    results = decide_all_countries(
        world=world, turn=1, memory_store=MemoryStore(), gateway=gw,
    )
    assert len(results) == len(world.countries)
    assert {r.agent_call.model for r in results} == {MODEL_NAME}


def test_distinct_models_are_distinguishable_in_records():
    """导出的目的是对比模型，因此不同模型必须能区分开。"""
    world = _world()
    cid = _country_ids(world)[0]
    seen = set()
    for name in ("model-alpha", "model-beta"):
        gw = LlmGateway(LlmConfig(model=name), transport=_ok_transport)
        ac = decide_for_country(
            world=world, country_id=cid, turn=1,
            memory_store=MemoryStore(), gateway=gw,
        ).agent_call
        seen.add(ac.model)
    assert seen == {"model-alpha", "model-beta"}


# ---------------------------------------------------------------- 兼容与边界

def test_legacy_gateway_with_private_config_still_resolves_model():
    """兼容分支：只有 _config 的自定义/旧网关仍能取到模型名。"""
    world = _world()
    gw = _LegacyPrivateConfigGateway("legacy-model-1")
    cid = _country_ids(world)[0]
    ac = decide_for_country(
        world=world, country_id=cid, turn=1,
        memory_store=MemoryStore(), gateway=gw,
    ).agent_call
    assert ac.model == "legacy-model-1"


def test_gateway_without_any_config_does_not_raise():
    """边界：拿不到配置时应降级为空字符串，而不是 AttributeError。"""

    class _NoConfigGateway:
        def call(self, *, role, system, user, country_id="__global__",
                 temperature=None, max_tokens=None) -> LlmResult:
            return LlmResult(
                text=GOOD, prompt_tokens=5, completion_tokens=2,
                total_tokens=7, latency_ms=3,
            )

    world = _world()
    cid = _country_ids(world)[0]
    ac = decide_for_country(
        world=world, country_id=cid, turn=1,
        memory_store=MemoryStore(), gateway=_NoConfigGateway(),
    ).agent_call
    assert ac.model == ""
    assert ac.status is AgentCallStatus.COMPLETED


def test_no_gateway_leaves_model_empty():
    """根本没调用过模型时，模型名应为空（不得凭空填写）。"""
    world = _world()
    cid = _country_ids(world)[0]
    ac = decide_for_country(
        world=world, country_id=cid, turn=1,
        memory_store=MemoryStore(), gateway=None,
    ).agent_call
    assert ac.status is AgentCallStatus.DEGRADED
    assert ac.model == ""


def test_transport_failure_leaves_model_empty():
    """传输层失败时没有模型输出，不属于语料，模型名保持为空。"""

    def _always_timeout(method, url, headers, body, timeout):
        raise LlmTimeout("simulated timeout")

    world = _world()
    gw = LlmGateway(
        LlmConfig(model=MODEL_NAME, transport_retries=0), transport=_always_timeout
    )
    cid = _country_ids(world)[0]
    ac = decide_for_country(
        world=world, country_id=cid, turn=1,
        memory_store=MemoryStore(), gateway=gw,
    ).agent_call
    assert ac.status is AgentCallStatus.DEGRADED
    assert ac.model == ""
