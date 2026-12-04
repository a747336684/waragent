# -*- coding: utf-8 -*-
"""不依赖 pytest 的回归自检（§6.5 单消息投递 + §6.6 数值精确化）。

用法：cd backend && python3 verify_v5.py
"""
from __future__ import annotations

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.agents.memories import MemoryStore
from app.agents.prompt_builder import SECTION_BUDGETS, TOTAL_BUDGET, render_prompt
from app.agents.state_compiler import compile_decision_package
from app.domain.enums import SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "scenarios", "default_world.yaml")

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}  {detail[:400]}")
        failures.append(name)


def build_world() -> WorldState:
    lr = load_scenario(SCENARIO)
    sim = Simulation(
        id="sim-verify",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=lr.scenario.max_turns or 20,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


print("\n[1] 单消息投递：身份与输出协议必须在同一条消息里")
world = build_world()
cid = sorted(world.countries.keys())[0]
pkg = compile_decision_package(
    country_id=cid, world=world, memory_store=MemoryStore(), changes_last_turn=()
)
r = render_prompt(pkg)
check("system 段为空", r.system == "", repr(r.system))
check("user == prompt_text", r.user == r.prompt_text)
check("以 [ROLE] 开头", r.prompt_text.startswith("[ROLE]"), r.prompt_text[:60])
# 注：“[LEGAL_ACTIONS]”字面也出现在 OUTPUT_PROTOCOL 的叙述里，因此段头匹配带上行首位置。
order = [
    0 if r.prompt_text.startswith("[ROLE]") else -1,
]
for x in (
    "[OUTPUT_PROTOCOL]", "[MEMORY]", "[CURRENT_DASHBOARD]",
    "[ACTIVE_RELATIONS]", "[WAR_SITUATION]", "[CHANGES_SINCE_LAST_TURN]",
    "[ACTIVE_COMMITMENTS]", "[LEGAL_ACTIONS]", "[REMINDER]",
):
    order.append(r.prompt_text.find("\n\n" + x))
check("10 段顺序正确且均存在", all(x >= 0 for x in order) and order == sorted(order), str(order))
check("<DECISION> 协议已在正文内", "<DECISION>" in r.prompt_text and "</DECISION>" in r.prompt_text)
check("末尾提醒重申格式", "<DECISION>" in r.prompt_text[r.prompt_text.rfind("[REMINDER]"):])
check("总预算不超限", r.total_tokens <= TOTAL_BUDGET, f"{r.total_tokens} > {TOTAL_BUDGET}")
over = {k: v for k, v in r.section_tokens.items() if v > SECTION_BUDGETS[k]}
check("各段预算不超限", not over, str(over))

print("\n[2] 本国指标精确化（与世界状态一致）")
c = world.countries[cid]
dash = r.sections["CURRENT_DASHBOARD"]
for label, text in [
    ("国库", f"{c.treasury:,}"),
    ("粮食", f"{c.food_stock:,}"),
    ("预备人力", f"{c.manpower_available:,}"),
    ("已动员", f"{c.manpower_mobilized:,}"),
    ("稳定", f"{c.stability:.2f}"),
    ("战争疲劳", f"{c.war_exhaustion:.2f}"),
    ("工业", f"{c.industry:.2f}"),
]:
    check(f"DASHBOARD 包含精确{label} {text}", text in dash, dash)
check("档位词仍作为注释保留", "（" in dash and "）" in dash, dash)
check("ROLE persona 为精确系数", bool(re.search(r"\d\.\d{2}", r.sections["ROLE"])), r.sections["ROLE"])

print("\n[3] 他国真值仍不得泄露")
rel = r.sections["ACTIVE_RELATIONS"]
own_vals = {c.treasury, c.food_stock, c.manpower_available, c.manpower_mobilized}
leaks = []
for other_id, o in world.countries.items():
    if other_id == cid:
        continue
    for v in (o.treasury, o.food_stock, o.manpower_available, o.manpower_mobilized):
        if v >= 100 and v not in own_vals and (str(v) in rel or f"{v:,}" in rel):
            leaks.append((other_id, v))
check("ACTIVE_RELATIONS 无他国精确真值", not leaks, str(leaks))

print("\n[4] 网关请求形态（默认最小能力）")
seen = {}


def fake_transport(method, url, headers, body, timeout):
    seen["payload"] = json.loads(body)
    return 200, {}, json.dumps(
        {"choices": [{"message": {"content": "OK"}}]}
    ).encode("utf-8")


gw = LlmGateway(LlmConfig(), transport=fake_transport)
res = gw.call(role="leader", system="SYS段", user="正文", country_id=cid)
payload = seen["payload"]
check("只发一条消息", len(payload["messages"]) == 1, str(payload["messages"]))
check("角色为 user", payload["messages"][0]["role"] == "user")
check("system 已前置合并", payload["messages"][0]["content"] == "SYS段\n\n正文")
check("不发 temperature", "temperature" not in payload)
check("不发 max_tokens", "max_tokens" not in payload)
check("记录实际请求全文", res.request_text == "SYS段\n\n正文", res.request_text)
check("传输画像正确", res.transport_profile == "plain_text_single_message", res.transport_profile)

print("\n[5] 兼容接口支持时才启用 system / 采样参数")
gw2 = LlmGateway(
    LlmConfig(supports_system_role=True, supports_sampling_params=True),
    transport=fake_transport,
)
res2 = gw2.call(role="leader", system="SYS", user="U", country_id=cid, temperature=0.3, max_tokens=64)
p2 = seen["payload"]
check("拆为 system + user", [m["role"] for m in p2["messages"]] == ["system", "user"], str(p2["messages"]))
check("采样参数已发送", p2.get("temperature") == 0.3 and p2.get("max_tokens") == 64, str(p2))
check("传输画像为 system_plus_user", res2.transport_profile == "system_plus_user")

print("\n[6] 决策链路：AgentCall 记录实际发送全文")
from app.engine.decision_service import decide_for_country

DECISION_TEXT = (
    "<DECISION>\n"
    "ASSESSMENT: 局势平稳。\n"
    "STRATEGIC_GOAL: 巩固防线。\n"
    "MAIN_ACTION: HOLD\n"
    "TARGET: NONE\n"
    "PARAMETERS: commitment=NONE\n"
    "DIPLOMATIC_ACTION_1: NONE\n"
    "DIPLOMATIC_ACTION_2: NONE\n"
    "PUBLIC_MESSAGE: NONE\n"
    "</DECISION>"
)

sent = {}


def decision_transport(method, url, headers, body, timeout):
    sent["payload"] = json.loads(body)
    return 200, {}, json.dumps(
        {"choices": [{"message": {"content": DECISION_TEXT}}]}
    ).encode("utf-8")


out = decide_for_country(
    world=world,
    country_id=cid,
    turn=1,
    memory_store=MemoryStore(),
    gateway=LlmGateway(LlmConfig(), transport=decision_transport),
    changes_last_turn=(),
)
ac = out.agent_call
sent_text = sent["payload"]["messages"][0]["content"]
check("决策轮也只发一条 user", len(sent["payload"]["messages"]) == 1)
check("实际发送含 [ROLE]", "[ROLE]" in sent_text)
check("实际发送含 <DECISION> 协议", "<DECISION>" in sent_text)
check("prompt_system 为空", ac.prompt_system == "", ac.prompt_system[:80])
check("prompt_user == 实际发送全文", ac.prompt_user == sent_text)
check("记录传输画像", ac.transport_profile == "plain_text_single_message", ac.transport_profile)
check("未降级为 HOLD 失败", not ac.parse_errors, str(ac.parse_errors))

print("\n" + "=" * 60)
if failures:
    print(f"FAILED: {len(failures)} 项")
    for f in failures:
        print(" -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
