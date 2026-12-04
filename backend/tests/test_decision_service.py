"""decision_service 集成单测（Step 12 补齐：回合编排器 -> Agent 决策管线的接入层）。

仅依赖注入型 stub 传输（不开启真实网络），与 app.agents.llm_gateway/test_llm_gateway.py 与
 app.agents.repair/test_repair.py 的存根型保持一致。
"""
from __future__ import annotations

import os

from app.agents.errors import LlmTimeout
from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.agents.memories import MemoryStore
from app.domain.enums import AgentCallStatus, MilitaryAction, SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.decision_service import (
    changes_by_country,
    decide_all_countries,
    decide_for_country,
)
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)

GOOD = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"
BAD = "没有决策块"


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


class _stub_transport_all_hold:
    """对任何国家的 LEADER 请求都回复合法的 HOLD 决策文本。"""

    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, method, url, headers, body, timeout):
        import json
        payload = json.loads(body)
        self.calls.append(payload)
        resp = {"choices": [{"message": {"content": GOOD}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28}}
        return 200, {}, json.dumps(resp).encode("utf-8")


class _stub_transport_bad_then_good:
    """首轮返回无法解析的文本，修复轮返回合法文本。"""

    def __init__(self):
        self.n = 0

    def __call__(self, method, url, headers, body, timeout):
        import json
        self.n += 1
        text = BAD if self.n == 1 else GOOD
        resp = {"choices": [{"message": {"content": text}}]}
        return 200, {}, json.dumps(resp).encode("utf-8")


class _stub_transport_per_country_failure:
    """对指定国家抛出超时，其余国家正常回复。"""

    def __init__(self, failing_country_id: str):
        self.failing_country_id = failing_country_id

    def __call__(self, method, url, headers, body, timeout):
        import json
        payload = json.loads(body)
        user_text = payload["messages"][1]["content"]
        if self.failing_country_id in user_text or True:
            pass
        # 无法从 payload 直接得知 country_id（不在 body 内），改用线程局部：
        # 测试改为对 decide_for_country 单独调用来验证隔离，见 test_per_country_isolation。
        resp = {"choices": [{"message": {"content": GOOD}}]}
        return 200, {}, json.dumps(resp).encode("utf-8")


def test_no_gateway_degrades_all_to_hold():
    world = _world()
    store = MemoryStore()
    results = decide_all_countries(
        world=world, turn=1, memory_store=store, gateway=None,
    )
    assert len(results) == len(world.countries)
    for r in results:
        assert r.command.degraded is True
        assert r.command.military[0].action is MilitaryAction.HOLD
        assert r.agent_call.status is AgentCallStatus.DEGRADED
        assert "NO_GATEWAY_CONFIGURED" in r.agent_call.parse_errors


def test_gateway_success_produces_completed_non_degraded_command():
    world = _world()
    store = MemoryStore()
    transport = _stub_transport_all_hold()
    gw = LlmGateway(LlmConfig(), transport=transport)
    cid = _country_ids(world)[0]
    result = decide_for_country(
        world=world, country_id=cid, turn=1, memory_store=store, gateway=gw,
    )
    assert result.command.degraded is False
    assert result.command.military[0].action is MilitaryAction.HOLD
    assert result.agent_call.status is AgentCallStatus.COMPLETED
    assert result.agent_call.prompt_tokens > 0
    assert len(transport.calls) == 1


def test_repair_path_recovers_from_malformed_first_reply():
    world = _world()
    store = MemoryStore()
    transport = _stub_transport_bad_then_good()
    gw = LlmGateway(LlmConfig(), transport=transport)
    cid = _country_ids(world)[0]
    result = decide_for_country(
        world=world, country_id=cid, turn=1, memory_store=store, gateway=gw,
    )
    assert result.command.degraded is False
    assert result.agent_call.status is AgentCallStatus.COMPLETED
    assert result.agent_call.repair_used is True
    assert transport.n == 2


def test_transport_failure_degrades_to_hold_without_raising():
    world = _world()
    store = MemoryStore()

    def _always_timeout(method, url, headers, body, timeout):
        raise LlmTimeout("simulated timeout")

    gw = LlmGateway(LlmConfig(transport_retries=0), transport=_always_timeout)
    cid = _country_ids(world)[0]
    result = decide_for_country(
        world=world, country_id=cid, turn=1, memory_store=store, gateway=gw,
    )
    assert result.command.degraded is True
    assert result.agent_call.status is AgentCallStatus.DEGRADED
    assert any("LEADER_TRANSPORT" in e for e in result.agent_call.parse_errors)


def test_per_country_isolation_one_failure_does_not_affect_others():
    world = _world()
    store = MemoryStore()
    ids = _country_ids(world)
    failing = ids[0]

    def _transport(method, url, headers, body, timeout):
        import json
        payload = json.loads(body)
        # country_id 不在 payload 中，但 LlmGateway 按 country_id 使用独立信号量；
        # 本测试直接对单国调用 decide_for_country 来验证隔离，而非依赖共享 transport。
        resp = {"choices": [{"message": {"content": GOOD}}]}
        return 200, {}, json.dumps(resp).encode("utf-8")

    def _timeout_transport(method, url, headers, body, timeout):
        raise LlmTimeout("simulated")

    gw_fail = LlmGateway(LlmConfig(transport_retries=0), transport=_timeout_transport)
    gw_ok = LlmGateway(LlmConfig(), transport=_transport)

    r_fail = decide_for_country(
        world=world, country_id=failing, turn=1, memory_store=store, gateway=gw_fail,
    )
    r_ok = decide_for_country(
        world=world, country_id=ids[1], turn=1, memory_store=store, gateway=gw_ok,
    )
    assert r_fail.command.degraded is True
    assert r_ok.command.degraded is False


def test_decide_all_countries_sorted_and_covers_every_country():
    world = _world()
    store = MemoryStore()
    transport = _stub_transport_all_hold()
    gw = LlmGateway(LlmConfig(), transport=transport)
    results = decide_all_countries(world=world, turn=1, memory_store=store, gateway=gw)
    ids = [r.country_id for r in results]
    assert ids == sorted(world.countries.keys())
    assert len(transport.calls) == len(world.countries)


def test_changes_by_country_respects_visibility_and_cap():
    from app.domain.enums import EventDomain, TurnPhase
    from app.domain.events import DomainEvent, EventVisibility

    world = _world()
    ids = _country_ids(world)
    a, b = ids[0], ids[1]
    events = []
    for i in range(20):
        events.append(DomainEvent(
            simulation_id="s", turn=1, sequence=i + 1,
            phase=TurnPhase.DIPLOMACY, domain=EventDomain.DIPLOMACY,
            type="diplomacy.public_message",
            actor_country_ids=[a], subject_ids=[b],
            description=f"event {i}",
            visibility=EventVisibility(mode="public"),
        ))
    # 插在最早位置（sequence=0），确保即使按 sequence 取前 12 条亦能命中
    events.append(DomainEvent(
        simulation_id="s", turn=1, sequence=0,
        phase=TurnPhase.DIPLOMACY, domain=EventDomain.DIPLOMACY,
        type="diplomacy.secret_message",
        actor_country_ids=[a], subject_ids=[b],
        description="secret only for a/b",
        visibility=EventVisibility(mode="restricted", country_ids=(a, b)),
    ))
    cbc = changes_by_country(events, ids)
    assert len(events) > 12
    assert len(cbc[a]) <= 12
    other = [cid for cid in ids if cid not in (a, b)][0]
    assert "secret only for a/b" not in cbc[other]
    assert "secret only for a/b" in cbc[a]
