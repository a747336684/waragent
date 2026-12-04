"""端到端回归：真实「LLM 文本 → parse → validate → 引擎执行」链路。

历史缺陷：validator 产出的 payload 键与 engine 消费的键不一致，单测因手写
引擎形状 payload 而漏检。本脚本刻意走完整链路，断言这些动作真正生效。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, ".")

from app.agents.action_validator import validate
from app.agents.response_parser import parse
from app.agents.state_compiler import build_legal_actions
from app.domain.enums import (
    DiplomaticAction, SimulationStatus, TreatyType, WarStatus,
)
from app.domain.models import Agreement, Simulation
from app.domain.world import WorldState
from app.engine.diplomacy import apply_diplomacy
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(os.path.dirname(__file__), "app", "scenarios", "default_world.yaml")

_PASS = 0
_FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global _PASS, _FAIL
    if cond:
        _PASS += 1
        print(f"  PASS  {name}")
    else:
        _FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def make_world() -> WorldState:
    lr = load_scenario(SCENARIO)
    sim = Simulation(
        id="s", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=1, max_turns=50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def run_diplomatic(world, cid, text):
    parsed = parse(text)
    cmdset = validate(parsed, world=world, country_id=cid, turn=1, source_agent_call_id="ac")
    _, events = apply_diplomacy(world, 1, {cid: cmdset})
    return cmdset, events


def _two_countries(world):
    ids = sorted(world.countries.keys())
    return ids[0], ids[1]


# ---------------------------------------------------------------- 1) 宣战
def test_declare_war_executes():
    world = make_world()
    a, b = _two_countries(world)
    wars_before = len(world.wars)
    text = (
        "<DECISION>\nMAIN_ACTION: HOLD\n"
        f"DIPLOMATIC_ACTION_1: DECLARE_WAR | {b} | 边境冲突 目标 TAKE_REGION\n"
        "</DECISION>"
    )
    cmdset, _ = run_diplomatic(world, a, text)
    dip = cmdset.diplomatic[0]
    check("validator: DECLARE_WAR 设置 casus_belli", bool(dip.payload.get("casus_belli")), repr(dip.payload))
    check("validator: war_goals 仍为字符串列表（不破坏既有单测契约）",
          dip.payload.get("war_goals") == ["TAKE_REGION"], repr(dip.payload.get("war_goals")))
    new_wars = [w for w in world.wars.values() if a in w.attackers and b in w.defenders]
    check("engine: 真正建立了战争", len(world.wars) == wars_before + 1 and bool(new_wars),
          f"wars={len(world.wars)} before={wars_before}")
    if new_wars:
        w = new_wars[0]
        check("engine: 战争状态 ACTIVE", w.status is WarStatus.ACTIVE, str(w.status))
        check("engine: casus_belli 非「未声明」", w.casus_belli and w.casus_belli != "未声明", w.casus_belli)
        check("engine: war_goals 已落地", len(w.war_goals) >= 1, str(w.war_goals))


# ---------------------------------------------------------------- 2) 公开声明正文
def test_public_message_carries_text():
    world = make_world()
    a, b = _two_countries(world)
    body = "我们呼吁全体邻国立即停火并回到谈判桌"
    text = (
        "<DECISION>\nMAIN_ACTION: HOLD\n"
        f"DIPLOMATIC_ACTION_1: SEND_PUBLIC_MESSAGE | {b} | {body}\n"
        "</DECISION>"
    )
    cmdset, events = run_diplomatic(world, a, text)
    dip = cmdset.diplomatic[0]
    check("validator: 消息 payload 带 text", dip.payload.get("text") == body, repr(dip.payload.get("text")))
    msg_events = [e for e in events if e.type == "diplomacy.public_message"]
    check("engine: 生成公开声明事件", bool(msg_events), str([e.type for e in events]))
    if msg_events:
        ev = msg_events[0]
        check("engine: 正文长度非 0", ev.numeric_impact.get("length", 0) == len(body),
              str(ev.numeric_impact))
        check("engine: 描述含正文", body[:10] in ev.description, ev.description)


# ---------------------------------------------------------------- 3) 密信正文
def test_secret_message_carries_text():
    world = make_world()
    a, b = _two_countries(world)
    body = "我方愿在私下提供粮食援助以换取你方中立"
    text = (
        "<DECISION>\nMAIN_ACTION: HOLD\n"
        f"DIPLOMATIC_ACTION_1: SEND_SECRET_MESSAGE | {b} | {body}\n"
        "</DECISION>"
    )
    _, events = run_diplomatic(world, a, text)
    ev = [e for e in events if e.type == "diplomacy.secret_message"]
    check("engine: 生成密信事件", bool(ev), str([e.type for e in events]))
    if ev:
        check("engine: 密信正文长度非 0", ev[0].numeric_impact.get("length", 0) == len(body),
              str(ev[0].numeric_impact))


# ---------------------------------------------------------------- 4) 毁约
def test_break_treaty_executes():
    world = make_world()
    a, b = _two_countries(world)
    world.agreements["ag-e2e"] = Agreement(
        id="ag-e2e", type=TreatyType.NON_AGGRESSION, parties=[a, b],
        start_turn=0, active=True,
    )
    text = (
        "<DECISION>\nMAIN_ACTION: HOLD\n"
        f"DIPLOMATIC_ACTION_1: BREAK_TREATY | {b} | 对方屡次挑衅，我方废止此约\n"
        "</DECISION>"
    )
    cmdset, events = run_diplomatic(world, a, text)
    dip = cmdset.diplomatic[0]
    check("validator: BREAK_TREATY 解析出 agreement_id",
          dip.payload.get("agreement_id") == "ag-e2e", repr(dip.payload.get("agreement_id")))
    check("engine: 条约已失效", world.agreements["ag-e2e"].active is False,
          str(world.agreements["ag-e2e"].active))
    check("engine: 生成毁约事件",
          any(e.type == "diplomacy.treaty_broken" for e in events),
          str([e.type for e in events]))


# ------------------------------------------ 5) LEGAL_ACTIONS 告知 LLM 的外交动作
def test_legal_actions_advertise_secret_message():
    world = make_world()
    a, _ = _two_countries(world)
    la = build_legal_actions(a, world)
    names = {act for act, _ in la.diplomatic}
    check("LEGAL_ACTIONS: 含 SEND_SECRET_MESSAGE", "SEND_SECRET_MESSAGE" in names, str(names))
    check("LEGAL_ACTIONS: 和平期不含 CALL_TO_ARMS", "CALL_TO_ARMS" not in names, str(names))


if __name__ == "__main__":
    for fn in (
        test_declare_war_executes,
        test_public_message_carries_text,
        test_secret_message_carries_text,
        test_break_treaty_executes,
        test_legal_actions_advertise_secret_message,
    ):
        print(f"[{fn.__name__}]")
        fn()
    print(f"\n==== e2e: {_PASS} passed, {_FAIL} failed ====")
    sys.exit(1 if _FAIL else 0)
