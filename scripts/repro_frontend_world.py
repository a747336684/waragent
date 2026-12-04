# -*- coding: utf-8 -*-
"""v1.25 回归：前端生成的世界（不写 hex_warfare）必须自动跑格层战争。"""
import sys, pathlib, yaml

ROOT = pathlib.Path("/data/wa")
sys.path.insert(0, str(ROOT / "backend"))

from app.scenarios.loader import load_scenario_dict  # noqa: E402
from app.domain.models import Simulation  # noqa: E402
from app.domain.world import WorldState  # noqa: E402
from app.agents.state_compiler import build_legal_actions  # noqa: E402

SRC = ROOT / "backend/app/scenarios/default_world.yaml"

raw = yaml.safe_load(SRC.read_text(encoding="utf-8"))
raw.pop("hex_warfare", None)          # 模拟前端生成器 / 预设快照：根本没有这个字段
res = load_scenario_dict(raw)
print("hex_warfare after load   =", res.scenario.hex_warfare)

sim = Simulation(id="repro", scenario_id="repro", random_seed=7, max_turns=50)
world = WorldState.from_scenario(sim, res.scenario)
print("world.hex_warfare        =", world.hex_warfare, "| hex_grid cells =", len(world.hex_grid))

cid = sorted(world.countries)[0]
la = build_legal_actions(cid, world)
print("hex_mode flag            =", la.hex_mode)
print("region_notes             =", la.region_notes)
for name, targets in la.main_military:
    if targets:
        print(f"  {name}: {', '.join(targets)}")

raw2 = yaml.safe_load(SRC.read_text(encoding="utf-8"))
raw2["hex_warfare"] = False
print("explicit false respected =", load_scenario_dict(raw2).scenario.hex_warfare is False)
