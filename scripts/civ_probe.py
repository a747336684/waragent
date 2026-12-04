#!/usr/bin/env python3
"""A6 deterministic world-balance probe (population/construction/trade/scoring)."""
from __future__ import annotations
import argparse, hashlib, json, sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
ROOT=Path(__file__).resolve().parents[1]; BACKEND=ROOT/"backend"; sys.path.insert(0,str(BACKEND))
from app.domain import civ
from app.domain.civ import CivAllocation, WorksRequest, plan_works
from app.domain.enums import FacilityKind, WorksStatus
from app.domain.hexgrid import ensure_hex_grid, grid_neighbors
from app.domain.models import Simulation
from app.domain.modifiers import turn_modifiers
from app.domain.ruleset import load_ruleset_by_id
from app.domain.world import WorldState
from app.engine import economy
from app.engine.civ_world_hooks import advance_construction, apply_cell_taxation, apply_population_turn, apply_trade_turn
from app.engine.population import apply_war_damage, cell_capacity, reset_population_state
from app.engine.registry_bootstrap import bootstrap_registries, reset_registries
from app.engine.scoring import compute_scores
from app.persistence.snapshots import dump_world
from app.scenarios.loader import load_scenario
DEFAULT_SCENARIO=ROOT/"scenarios"/"default_world.yaml"; DEFAULT_SEED=20260728; DEFAULT_TURNS=50
FIXED_CREATED_AT=datetime(2026,7,28,tzinfo=UTC)
PEACE_BUILD_ORDER=(FacilityKind.MARKET,FacilityKind.WORKSHOP,FacilityKind.GRANARY,FacilityKind.ROAD,FacilityKind.FORTRESS,FacilityKind.WORKSHOP,FacilityKind.MARKET)
CONQUEST_BUILD_ORDER=(FacilityKind.FORTRESS,); CAPTURE_TURNS={10,20,30,40}
@dataclass(frozen=True)
class ProbeRun: report: dict[str,Any]; canonical_world_json: str
def canonical_world_json(world):
    return json.dumps(world.model_dump(mode="json"),ensure_ascii=False,sort_keys=True,separators=(",",":"))
def fresh_world(*,turns:int,seed:int,simulation_id:str="a6-civ-probe"):
    reset_registries(); reset_population_state(); civ._RULESET_CACHE.pop("classical",None); bootstrap_registries()
    scenario=load_scenario(DEFAULT_SCENARIO).scenario.model_copy(update={"ruleset_id":"classical"})
    sim=Simulation(id=simulation_id,scenario_id="default-world",max_turns=turns,random_seed=seed,created_at=FIXED_CREATED_AT)
    world=WorldState.from_scenario(sim,scenario); ensure_hex_grid(world); return world
def controlled_keys(world,cid): return sorted(k for k,c in world.hex_grid.items() if c.controller_country_id==cid and k in world.cell_state)
def orders(world,cid): return world.works_queue.get(cid,[])
def completed_count(world,cid): return sum(o.status is WorksStatus.COMPLETED for o in orders(world,cid))
def live_order(world,cid): return any(o.status in {WorksStatus.QUEUED,WorksStatus.IN_PROGRESS} for o in orders(world,cid))
def plan_policy(world,turn,cid,build_order):
    # D-217：每回合 DECISION 都落一张新拨付；UPKEEP T+1 只消费这张 T 记录。
    allocation=CivAllocation(turn=turn,works_gold=400.0,research_gold=0.0,research_share=0.0,grant_basis="ADOPTED")
    world.civ_allocation[cid]=allocation
    done=completed_count(world,cid)
    if done>=len(build_order) or live_order(world,cid): return
    facility=build_order[done]; target=None
    for key in controlled_keys(world,cid):
        state=world.cell_state[key]
        if len(state.facilities)<state.facility_slots and facility not in state.facilities: target=key; break
    if target is None: return
    plan_works(world,cid,[WorksRequest(cell_key=target,facility=facility,priority=1)],allocation)
def capture(world,conquest,protected):
    for key in sorted(world.hex_grid):
        cell=world.hex_grid[key]
        if cell.controller_country_id in {conquest,protected}: continue
        if any(n.controller_country_id==conquest for n in grid_neighbors(world.hex_grid,cell)):
            cell.controller_country_id=conquest; return key
    return None
def population(world,cid): return sum(world.cell_state[k].population for k in controlled_keys(world,cid))
def capacity(world,cid,turn):
    rs=load_ruleset_by_id(world.ruleset_id); mods=turn_modifiers(world,turn)
    return sum(cell_capacity(world,world.hex_grid[k],mods,rs,rs.population) or 0.0 for k in controlled_keys(world,cid))
def income(events,cid,event_type,key):
    for e in events:
        if e.type==event_type and cid in e.actor_country_ids: return float(e.numeric_impact.get(key,0.0))
    return 0.0
def score_payload(s): return {"territory_points":round(float(s.territory_points),6),"development_points":round(float(s.development_points),6),"economy_points":round(float(s.economy_points),6),"total_score":round(float(s.score),6)}
def run_probe(*,turns:int=DEFAULT_TURNS,seed:int=DEFAULT_SEED):
    world=fresh_world(turns=turns,seed=seed); peace,conquest=sorted(world.countries)[:2]
    init_cells={x:len(controlled_keys(world,x)) for x in (peace,conquest)}; init_pop={x:population(world,x) for x in (peace,conquest)}
    first_bytes=len(dump_world(world).encode()); captures=[]; econ_events=[]
    for turn in range(1,turns+1):
        world.simulation.current_turn=turn; turn_modifiers(world,turn); seq=0
        seq+=len(apply_population_turn(world,turn,seq)); seq+=len(apply_cell_taxation(world,turn,seq)); seq+=len(apply_trade_turn(world,turn,seq)); seq+=len(advance_construction(world,turn,seq))
        world,econ_events=economy.apply_upkeep(world,turn,seq_start=seq); seq+=len(econ_events)
        if turn in CAPTURE_TURNS:
            key=capture(world,conquest,peace)
            if key:
                c=world.countries[conquest]; c.treasury=max(0,c.treasury-100); c.war_exhaustion=min(1.0,c.war_exhaustion+0.05); apply_war_damage(world,turn,seq); captures.append({"turn":turn,"cell_key":key})
        plan_policy(world,turn,peace,PEACE_BUILD_ORDER); plan_policy(world,turn,conquest,CONQUEST_BUILD_ORDER)
    board=compute_scores(world,turns); scores={e.country_id:e for e in board.entries}; final_cells={x:len(controlled_keys(world,x)) for x in (peace,conquest)}
    def branch(cid):
        pop=population(world,cid); cap=capacity(world,cid,turns); tax=income(econ_events,cid,"economy.tax_income","tax_income"); trade=income(econ_events,cid,"economy.trade_income","trade_income"); gross=tax+trade
        return {"country_id":cid,"initial_controlled_cells":init_cells[cid],"final_controlled_cells":final_cells[cid],"controlled_cell_change":final_cells[cid]-init_cells[cid],"completed_facilities":completed_count(world,cid),"initial_population":init_pop[cid],"final_population":pop,"population_ratio":round(pop/init_pop[cid],6),"population_capacity":round(cap,3),"population_capacity_ratio":round(pop/cap,6) if cap else None,"tax_income_last_turn":tax,"trade_income_last_turn":trade,"trade_share_of_gross_fiscal":round(trade/gross,6) if gross else 0.0,"treasury":world.countries[cid].treasury,"score":score_payload(scores[cid])}
    p=branch(peace); c=branch(conquest); c["captures"]=captures; canonical=canonical_world_json(world); rs=load_ruleset_by_id(world.ruleset_id)
    dev=p["score"]["development_points"]/c["score"]["development_points"]; total=p["score"]["total_score"]/c["score"]["total_score"]; blockade=p["trade_share_of_gross_fiscal"]*(1-float(rs.trade.blockaded_income_factor))
    report={"schema_version":1,"probe":"world-balance-probe","ruleset_id":world.ruleset_id,"seed":seed,"turns":turns,"turn_span_years":world.turn_span_years,"peaceful":p,"conquest":c,"metrics":{"development_ratio":round(dev,6),"total_score_ratio":round(total,6),"peace_controlled_cell_change":p["controlled_cell_change"],"peace_trade_share_of_gross_fiscal":p["trade_share_of_gross_fiscal"],"blockade_fiscal_shock":round(blockade,6)},"snapshot_bytes":{"first":first_bytes,"last":len(dump_world(world).encode()),"growth_ratio":round(len(dump_world(world).encode())/first_bytes,6)},"canonical_world_sha256":hashlib.sha256(canonical.encode()).hexdigest()}
    return ProbeRun(report,canonical)
def assert_acceptance(report):
    p=report["peaceful"]["score"]; c=report["conquest"]["score"]; assert p["development_points"]>0; assert p["development_points"]>=2*c["development_points"]; assert .70<=p["total_score"]/c["total_score"]<=1.30; assert report["metrics"]["peace_controlled_cell_change"]==0
def markdown_report(r):
    p=r["peaceful"]; c=r["conquest"]; m=r["metrics"]; s=r["snapshot_bytes"]
    return f"""# A6 World Balance Probe\n\nGenerated by `scripts/civ_probe.py`; measured values must not be hand-edited.\n\n- Ruleset: `{r['ruleset_id']}`; seed `{r['seed']}`; {r['turns']} × {r['turn_span_years']} years\n- Canonical final-world SHA-256: `{r['canonical_world_sha256']}`\n- Same-seed fresh-container replay: **PASS**\n\n| Hard metric | Result | Required |\n|---|---:|---:|\n| Peaceful development | {p['score']['development_points']:.3f} | > 0 |\n| Conquest development | {c['score']['development_points']:.3f} | baseline |\n| Development ratio | {m['development_ratio']:.3f}× | ≥ 2.000× |\n| Peaceful total score | {p['score']['total_score']:.3f} | — |\n| Conquest total score | {c['score']['total_score']:.3f} | — |\n| Total-score ratio | {m['total_score_ratio']:.3f}× | 0.700–1.300× |\n| Peaceful controlled-cell change | {m['peace_controlled_cell_change']} | 0 |\n\nCalibration: {p['completed_facilities']} peaceful facilities; population {p['initial_population']} → {p['final_population']} ({p['population_ratio']:.3f}×); end population/capacity {p['population_capacity_ratio']:.3f}; trade share {m['peace_trade_share_of_gross_fiscal']:.3%}; implied blockade fiscal shock {m['blockade_fiscal_shock']:.3%}; snapshot bytes {s['first']} → {s['last']} ({s['growth_ratio']:.3f}×).\n"""
def main(argv=None):
    ap=argparse.ArgumentParser(); ap.add_argument("--turns",type=int,default=DEFAULT_TURNS); ap.add_argument("--seed",type=int,default=DEFAULT_SEED); ap.add_argument("--json",type=Path); ap.add_argument("--markdown",type=Path); ap.add_argument("--no-assert",action="store_true"); a=ap.parse_args(argv)
    first=run_probe(turns=a.turns,seed=a.seed); second=run_probe(turns=a.turns,seed=a.seed); assert first.canonical_world_json==second.canonical_world_json
    if not a.no_assert: assert_acceptance(first.report)
    text=json.dumps(first.report,ensure_ascii=False,indent=2,sort_keys=True)+"\n"
    if a.json: a.json.parent.mkdir(parents=True,exist_ok=True); a.json.write_text(text,encoding="utf-8")
    if a.markdown: a.markdown.parent.mkdir(parents=True,exist_ok=True); a.markdown.write_text(markdown_report(first.report),encoding="utf-8")
    print(text,end=""); return 0
if __name__=="__main__": raise SystemExit(main())
