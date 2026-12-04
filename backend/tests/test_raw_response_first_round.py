"""Defect-EE 回归：`AgentCall.raw_response` 必须只保留**首轮**模型回复。

契约依据（施工文档 §3.1.7 AgentCall / 语料导出 A 接口）：
`AgentCall` 同时存在两个独立字段 `raw_response` 与 `raw_response_repair`，
而 `app/api/diagnostics.py` 的语料导出明确按“首轮 / 修复轮”两分：

    "output":             c.get("raw_response_repair") or raw,
    "output_first_round": raw,          # raw = c["raw_response"]

即 `raw_response` 的语义就是“首轮原文”。但 `app/agents/repair.py` 在修复轮后曾执行：

    agent_call.raw_response = (agent_call.raw_response or "") + "\\n---\\n" + (result.text or "")

把修复轮输出**追加**进首轮字段，导致 `output_first_round` 实际是
“首轮 + \\n---\\n + 修复轮”的拼接体，且与 `raw_response_repair` 重复存储。
后果：用该接口做“不同模型性格对比”时，首轮样本被修复轮污染，无法评估
模型“一次写对”的能力；错误导出 B 的 `raw_response_snippet` 也会把截断预算
花在拼接的后半段上。

本文件锁定修复后的字段职责，并同时保护 token 累加、修复提示记录等现有功能不被删除。
"""
from __future__ import annotations

import os

from app.agents.llm_gateway import LlmResult
from app.agents.repair import finalize_country_decision
from app.domain.enums import AgentCallStatus, SimulationStatus
from app.domain.events import AgentCall
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)

GOOD = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"
BAD = "首轮就没有决策块"
BAD2 = "修复轮也没有决策块"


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


def _ac() -> AgentCall:
    return AgentCall(
        simulation_id="s",
        turn=1,
        country_id="asteria",
        status=AgentCallStatus.GENERATING,
    )


class _FakeGateway:
    """测试替身（非生产代码）：按顺序返回预设回复。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list = []

    def call(self, *, role, system, user, country_id, temperature=None, max_tokens=None):
        self.calls.append({"role": role, "user": user, "country_id": country_id})
        text = self.replies.pop(0)
        return LlmResult(
            text=text, prompt_tokens=10, completion_tokens=5, total_tokens=15, latency_ms=1
        )


def _emulate_corpus_export(ac: AgentCall) -> dict:
    """复用 diagnostics.py 语料导出的字段映射逻辑（不需要 fastapi）。"""
    raw = ac.raw_response or ""
    return {
        "output": ac.raw_response_repair or raw,
        "output_first_round": raw,
    }


# ------------------------------------------------------------------ 核心回归
def test_raw_response_keeps_only_first_round_after_successful_repair():
    """Defect-EE 核心：修复成功后，raw_response 仍只能是首轮原文。"""
    gw = _FakeGateway([GOOD])
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1,
        agent_call=_ac(), gateway=gw,
    )
    ac = r.agent_call
    assert ac.status is AgentCallStatus.COMPLETED
    assert ac.repair_used is True
    assert ac.raw_response == BAD, (
        "Defect-EE：raw_response 被修复轮污染，实际为 %r" % ac.raw_response
    )
    assert "\n---\n" not in ac.raw_response
    assert GOOD not in ac.raw_response


def test_raw_response_repair_holds_the_repair_round():
    """修复轮原文必须完整保存在专用字段（功能不得丢失）。"""
    gw = _FakeGateway([GOOD])
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1,
        agent_call=_ac(), gateway=gw,
    )
    assert r.agent_call.raw_response_repair == GOOD


def test_raw_response_clean_even_when_repair_also_fails():
    """修复也失败、降级为 HOLD 时，首轮字段仍不得被拼接。"""
    gw = _FakeGateway([BAD2])
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1,
        agent_call=_ac(), gateway=gw,
    )
    ac = r.agent_call
    assert ac.status is AgentCallStatus.DEGRADED
    assert ac.raw_response == BAD, ac.raw_response
    assert ac.raw_response_repair == BAD2
    assert "\n---\n" not in ac.raw_response


def test_corpus_export_separates_first_round_from_repair_round():
    """语料导出的两个字段必须真正可区分（这才能对比模型“一次写对”能力）。"""
    gw = _FakeGateway([GOOD])
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1,
        agent_call=_ac(), gateway=gw,
    )
    sample = _emulate_corpus_export(r.agent_call)
    assert sample["output_first_round"] == BAD
    assert sample["output"] == GOOD
    assert sample["output"] != sample["output_first_round"]


# ------------------------------------------------- 保护：现有功能未被删除
def test_repair_still_sums_tokens_and_records_prompt():
    """修复不得附带删除 token 累加与修复提示记录。"""
    gw = _FakeGateway([GOOD])
    ac0 = _ac()
    ac0.prompt_tokens = 100
    ac0.completion_tokens = 20
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1,
        agent_call=ac0, gateway=gw,
    )
    ac = r.agent_call
    assert ac.prompt_tokens == 110, ac.prompt_tokens
    assert ac.completion_tokens == 25, ac.completion_tokens
    assert ac.repair_prompt, "修复提示未被记录"
    assert ac.validation_code, "首次失败的错误码未被记录"
    assert any("NO_DECISION_BLOCK" in e for e in ac.parse_errors)


def test_first_round_text_still_recoverable_for_diagnostics_snippet():
    """错误导出 B 的原文片段应能看到首轮内容（截断预算不被拼接占用）。"""
    gw = _FakeGateway([GOOD])
    r = finalize_country_decision(
        raw_text=BAD, world=_world(), country_id="asteria", turn=1,
        agent_call=_ac(), gateway=gw,
    )
    snippet = (r.agent_call.raw_response or "")[:1200]
    assert snippet == BAD
