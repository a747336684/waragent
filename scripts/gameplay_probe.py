#!/usr/bin/env python3
"""游戏性探针：跑满 50 回合，看终局分数到底由什么构成。

§34.1 的结论是「经济占 71.9~100% 的分数」——也就是攒钱赢，打仗白打。
这个脚本把结论量化，用来标定计分常数。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:8080/v1")

from app.agents.llm_gateway import LlmConfig, LlmGateway  # noqa: E402
from app.engine.scoring import (  # noqa: E402
    ECONOMY_DIMINISHING_EXPONENT,
    GOLD_PER_POINT,
    POINTS_PER_HEX,
    compute_scores,
)
from app.engine.turn_orchestrator import TurnOrchestrator  # noqa: E402
from app.persistence.database import Database  # noqa: E402
from app.persistence.snapshots import load_world  # noqa: E402
from app.persistence.repositories import SnapshotRepo  # noqa: E402
from app.scenarios.loader import load_scenario  # noqa: E402

SCENARIO_PATH = ROOT / "backend" / "app" / "scenarios" / "default_world.yaml"
GOOD = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"
NUM_TURNS = 50


def _stub(method, url, headers, body, timeout):
    return 200, {}, json.dumps({
        "choices": [{"message": {"content": GOOD}}],
        "usage": {"prompt_tokens": 18, "completion_tokens": 6,
                  "total_tokens": 24},
    }).encode("utf-8")


def main() -> int:
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    tmp.close()
    db = Database(tmp.name)
    gw = LlmGateway(LlmConfig(transport_retries=0), transport=_stub)
    orch = TurnOrchestrator(db, gateway=gw)
    lr = load_scenario(str(SCENARIO_PATH))
    sim = orch.bootstrap(lr.scenario, random_seed=7, max_turns=NUM_TURNS)

    for turn in range(NUM_TURNS):
        orch.advance(sim.id, expected_turn=turn,
                     idempotency_key=f"probe-{turn}")

    with db.transaction() as tx:
        world = load_world(
            SnapshotRepo.load(tx, sim.id, NUM_TURNS).payload_json
        )

    sb = compute_scores(world, NUM_TURNS)
    print("POINTS_PER_HEX=%.1f GOLD_PER_POINT=%.1f EXP=%.2f"
          % (POINTS_PER_HEX, GOLD_PER_POINT, ECONOMY_DIMINISHING_EXPONENT))
    print("%-12s %6s %8s %10s %10s %8s"
          % ("country", "hexes", "terr_pts", "econ_value", "econ_pts", "econ%"))
    shares = []
    for e in sb.entries:
        share = e.economy_points / e.score * 100 if e.score else 0.0
        shares.append(share)
        print("%-12s %6d %8.1f %10.0f %10.1f %7.1f%%"
              % (e.country_id, e.territory_hexes, e.territory_points,
                 e.economy_value, e.economy_points, share))
    print("economy share: min %.1f%%  max %.1f%%  avg %.1f%%"
          % (min(shares), max(shares), sum(shares) / len(shares)))

    # 边际权衡：再攒一回合的钱 vs 抢下一格
    top = sb.entries[0]
    per_turn = []
    for prev in (NUM_TURNS - 10, NUM_TURNS - 5):
        with db.transaction() as tx:
            w2 = load_world(
                SnapshotRepo.load(tx, sim.id, prev).payload_json
            )
        s2 = compute_scores(w2, prev)
        m = {e.country_id: e for e in s2.entries}[top.country_id]
        d_pts = (top.economy_points - m.economy_points) / (NUM_TURNS - prev)
        per_turn.append(d_pts)
        print("%s: econ_pts %.1f -> %.1f over %d turns = %+.2f pts/turn"
              % (top.country_id, m.economy_points, top.economy_points,
                 NUM_TURNS - prev, d_pts))
    print("\n>>> 囤积 %.2f 分/回合  vs  夺 1 格 = %.1f 分"
          % (per_turn[-1], POINTS_PER_HEX))
    print(">>> 一回合的囤积收益 = %.2f 格" % (per_turn[-1] / POINTS_PER_HEX))
    os.unlink(tmp.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
