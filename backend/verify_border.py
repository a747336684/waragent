# -*- coding: utf-8 -*-
"""和平期边境部署 + 侦察（§8.2 修订）回归自检。
usage: cd backend && python3 verify_border.py
"""
from __future__ import annotations
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.agents.state_compiler import build_legal_actions, _border_regions
from app.agents import action_validator as AV
from app.agents.response_parser import ParsedDecision, DiplomaticIntent
from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.enums import MilitaryAction, SimulationStatus, WarStatus
from app.domain.models import Simulation, War, WarGoal
from app.domain.enums import WarGoalType
from app.domain.world import WorldState
from app.engine.mobilization import apply_mobilization
from app.scenarios.loader import load_scenario

SCEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "scenarios", "default_world.yaml")
failures = []

def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else "  " + str(detail)[:300]))
    if not cond:
        failures.append(name)

def build_world():
    lr = load_scenario(SCEN)
    sim = Simulation(id="sim-border", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=1,
        max_turns=lr.scenario.max_turns or 20, random_seed=lr.scenario.random_seed)
    return WorldState.from_scenario(sim, lr.scenario)

world = build_world()
# 选一个确实拥有边境地区的国家
cid = None
for c in sorted(world.countries.keys()):
    if _border_regions(c, world):
        cid = c; break
check("存在拥有边境地区的国家（和平期）", cid is not None)
borders = _border_regions(cid, world)
print("    country=%s borders=%s" % (cid, borders))

print("\n[1] 和平期 LEGAL_ACTIONS 含边境目标")
la = build_legal_actions(cid, world)
mm = dict(la.main_military)
check("无战时 REINFORCE_FRONT 可用", "REINFORCE_FRONT" in mm)
check("无战时 RECON 可用", "RECON" in mm)
check("REINFORCE_FRONT 目标包含边境地区", all(b in mm.get("REINFORCE_FRONT", []) for b in borders))
check("RECON 目标包含边境地区", all(b in mm.get("RECON", []) for b in borders))
check("和平期 RAID_SUPPLY 不可用（仅前线）", "RAID_SUPPLY" not in mm)
check("和平期 WITHDRAW 不可用（仅前线）", "WITHDRAW" not in mm)

print("\n[2] validator 接受边境地区目标")
def mk_parsed(action, target):
    return ParsedDecision(assessment="x", strategic_goal="y",
        main_action=action, main_action_raw=action, target=target,
        commitment=None, diplomatic=[], public_message=None, block_text="b")

br = borders[0]
try:
    cmdset = AV.validate(mk_parsed("REINFORCE_FRONT", br), world=world, country_id=cid, turn=1, source_agent_call_id="t")
    check("REINFORCE_FRONT 边境地区通过校验", cmdset.military.target_id == br)
except AV.ValidationFailure as e:
    check("REINFORCE_FRONT 边境地区通过校验", False, e.code)
try:
    cmdset = AV.validate(mk_parsed("RECON", br), world=world, country_id=cid, turn=1, source_agent_call_id="t")
    check("RECON 边境地区通过校验", cmdset.military.target_id == br)
except AV.ValidationFailure as e:
    check("RECON 边境地区通过校验", False, e.code)
# RAID_SUPPLY 针对地区应拒（无前线）
try:
    AV.validate(mk_parsed("RAID_SUPPLY", br), world=world, country_id=cid, turn=1, source_agent_call_id="t")
    check("RAID_SUPPLY 针对边境地区被拒", False, "unexpectedly passed")
except AV.ValidationFailure as e:
    check("RAID_SUPPLY 针对边境地区被拒", e.code in (AV.ValidationCode.ACTION_NOT_AVAILABLE, AV.ValidationCode.TARGET_TYPE_MISMATCH), e.code)

print("\n[3] 引擎：边境部署增加 region.garrison")
c = world.countries[cid]
c.manpower_mobilized = max(c.manpower_mobilized, 5000)
c.treasury = max(c.treasury, 10_000_000)
g0 = world.regions[br].garrison
cmds = {cid: TurnCommandSet(turn=1, country_id=cid, assessment="a", strategic_goal="g",
    military=MilitaryCommand(action=MilitaryAction.REINFORCE_FRONT, target_id=br, commitment=0.5),
    diplomatic=[], public_message=None, degraded=False, source_agent_call_id="t")}
_, evs = apply_mobilization(world, 1, cmds, seq_start=0)
g1 = world.regions[br].garrison
check("garrison 增加", g1 > g0, "g0=%s g1=%s" % (g0, g1))
check("产生 border_deployed 事件", any(e.type == "mobilization.border_deployed" for e in evs), [e.type for e in evs])

print("\n[4] 引擎：边境侦察产生 intel 事件")
cmds2 = {cid: TurnCommandSet(turn=2, country_id=cid, assessment="a", strategic_goal="g",
    military=MilitaryCommand(action=MilitaryAction.RECON, target_id=br),
    diplomatic=[], public_message=None, degraded=False, source_agent_call_id="t")}
_, evs2 = apply_mobilization(world, 2, cmds2, seq_start=0)
recon_evs = [e for e in evs2 if e.type == "military.recon"]
check("产生 military.recon", len(recon_evs) == 1, [e.type for e in evs2])
check("recon 携带 observed_country_ids", recon_evs and "observed_country_ids" in recon_evs[0].numeric_impact, recon_evs[0].numeric_impact if recon_evs else None)
check("observed 含邻国", recon_evs and len(recon_evs[0].numeric_impact.get("observed_country_ids", [])) >= 1)

print("\n[5] 开战时前沿驻军并入前线部署")
# 找一个与 cid 接壤的邻国，就 br 地区建战
nb_country = None
for nb_id in world.regions[br].neighbors:
    nb = world.regions.get(nb_id)
    if nb and nb.controller_country_id and nb.controller_country_id != cid:
        nb_country = nb.controller_country_id; break
check("找到接壤邻国", nb_country is not None)
g_before_war = world.regions[br].garrison
world.wars["war_x"] = War(id="war_x", attackers=[cid], defenders=[nb_country],
    casus_belli="test", war_goals=[WarGoal(type=WarGoalType.REGIME_PRESSURE, target_country_id=nb_country)],
    start_turn=3, status=WarStatus.ACTIVE)
cmds3 = {cid: TurnCommandSet(turn=3, country_id=cid, assessment="a", strategic_goal="g",
    military=MilitaryCommand(action=MilitaryAction.HOLD),
    diplomatic=[], public_message=None, degraded=False, source_agent_call_id="t")}
_, evs3 = apply_mobilization(world, 3, cmds3, seq_start=0)
front_id = "front_war_x"
check("前线已创建", front_id in world.fronts, list(world.fronts.keys()))
if front_id in world.fronts:
    dep = world.fronts[front_id].deployment_by_country.get(cid, 0)
    check("前沿驻军已并入前线部署", dep >= g_before_war and g_before_war > 0, "dep=%s garrison_before=%s" % (dep, g_before_war))
    check("边境驻军已清零", world.regions[br].garrison == 0, world.regions[br].garrison)

print("\n" + "=" * 50)
if failures:
    print("FAILED: %d" % len(failures)); [print(" -", f) for f in failures]; sys.exit(1)
print("ALL BORDER CHECKS PASSED")
