"""v1.24 工具：把真实对局跑到指定回合，导出某国的 LEGAL_ACTIONS 段落。

用途：验证提示词里的目标是否已全部下放到六边形格，以及“目标参考”是否
真的逐格解释了每一个候选目标（旧版对进攻目标恒为空）。

    python3 scripts/prompt_dump.py [turn] [country_id]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

from app.agents.llm_gateway import LlmConfig, LlmGateway  # noqa: E402
from app.agents.state_compiler import build_legal_actions  # noqa: E402
from app.agents.prompt_builder import _render_legal_actions  # noqa: E402
from app.engine.turn_orchestrator import TurnOrchestrator  # noqa: E402
from app.persistence.database import Database  # noqa: E402
from app.persistence.repositories import SnapshotRepo  # noqa: E402
from app.persistence.snapshots import load_world  # noqa: E402
from app.scenarios.loader import load_scenario  # noqa: E402

SCENARIO = ROOT / "backend" / "app" / "scenarios" / "default_world.yaml"
DB_PATH = "/tmp/prompt_dump.sqlite"

_STUB = (
    "[DECISION]\n"
    "ASSESSMENT: hold\n"
    "MAIN_ACTION: HOLD\n"
    "TARGET: NONE\n"
    "COMMITMENT: 0\n"
    "DIPLOMATIC_ACTIONS:\n"
    "- NONE | NONE | \n"
    "PUBLIC_MESSAGE: -\n"
    "STRATEGIC_GOAL: -\n"
    "[/DECISION]\n"
)


def _stub(method, url, headers, body, timeout):
    return 200, {}, json.dumps({
        "choices": [{"message": {"content": _STUB}}],
        "usage": {"prompt_tokens": 18, "completion_tokens": 6,
                  "total_tokens": 24},
    }).encode("utf-8")


def main() -> None:
    turn = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    want = sys.argv[2] if len(sys.argv) > 2 else None

    Path(DB_PATH).unlink(missing_ok=True)
    db = Database(DB_PATH)
    gw = LlmGateway(LlmConfig(transport_retries=0), transport=_stub)
    orch = TurnOrchestrator(db, gateway=gw)
    scenario = load_scenario(str(SCENARIO)).scenario
    sim = orch.bootstrap(scenario, random_seed=7, max_turns=turn)
    for i in range(turn):
        orch.advance(sim.id, expected_turn=i, idempotency_key=f"dump-{i}")

    with db.transaction() as tx:
        world = load_world(SnapshotRepo.load(tx, sim.id, turn).payload_json)

    ids = sorted(world.countries.keys()) if want is None else [want]
    for cid in ids:
        la = build_legal_actions(cid, world)
        print("=" * 72)
        print(f"### {cid}（第 {turn} 回合）")
        print(_render_legal_actions(la))


if __name__ == "__main__":
    main()
