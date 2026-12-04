#!/usr/bin/env python3
"""黄金迹线：确定性 50 回合跑完后，对事件流求一个稳定摘要。

只要引擎行为变了，摘要就会变。与 test_stress_50_turns.py 用同一套 stub
传输与同一个种子（random_seed=7），不联网。

用法：python3 scripts/golden_trace.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:8080/v1")

from app.agents.errors import LlmTimeout  # noqa: E402
from app.agents.llm_gateway import LlmConfig, LlmGateway  # noqa: E402
from app.engine.turn_orchestrator import TurnOrchestrator  # noqa: E402
from app.persistence.database import Database  # noqa: E402
from app.scenarios.loader import load_scenario  # noqa: E402

SCENARIO_PATH = ROOT / "backend" / "app" / "scenarios" / "default_world.yaml"
GOOD = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"
BAD = "NO DECISION BLOCK HERE"
NUM_TURNS = 50


def _make_stub_transport(stats):
    def _transport(method, url, headers, body, timeout):
        stats["n_calls"] += 1
        n = stats["n_calls"]
        if n % 11 == 0:
            raise LlmTimeout("stub injected timeout")
        if n % 7 == 0 and n not in stats["already_repaired"]:
            stats["already_repaired"].add(n)
            return 200, {}, json.dumps(
                {"choices": [{"message": {"content": BAD}}]}
            ).encode("utf-8")
        return 200, {}, json.dumps({
            "choices": [{"message": {"content": GOOD}}],
            "usage": {
                "prompt_tokens": 18, "completion_tokens": 6, "total_tokens": 24,
            },
        }).encode("utf-8")
    return _transport


def main() -> int:
    tmp = tempfile.NamedTemporaryFile(
        prefix="waragent_golden_", suffix=".sqlite", delete=False
    )
    tmp.close()
    db = Database(tmp.name)
    stats = {"n_calls": 0, "already_repaired": set()}
    gw = LlmGateway(
        LlmConfig(transport_retries=0),
        transport=_make_stub_transport(stats),
    )
    orch = TurnOrchestrator(db, gateway=gw)
    lr = load_scenario(str(SCENARIO_PATH))
    sim = orch.bootstrap(lr.scenario, random_seed=7, max_turns=NUM_TURNS)

    turns_done = 0
    for turn in range(NUM_TURNS):
        orch.advance(
            sim.id, expected_turn=turn, idempotency_key=f"golden-{turn}"
        )
        turns_done += 1

    h = hashlib.blake2b(digest_size=8)
    with db.transaction() as tx:
        rows = tx.execute(
            "SELECT turn, sequence, phase, domain, type, payload_json "
            "FROM domain_events "
            "WHERE simulation_id=? ORDER BY turn, sequence, type",
            (sim.id,),
        ).fetchall()
        n_events = len(rows)
        for r in rows:
            h.update(("|".join([
                str(r["turn"]), str(r["sequence"]), str(r["phase"]),
                str(r["domain"]), str(r["type"]),
                json.dumps(
                    json.loads(r["payload_json"]).get("numeric_impact", {}),
                    sort_keys=True, ensure_ascii=False,
                ),
            ])).encode("utf-8"))

    print("turns      : %d" % turns_done)
    print("llm calls  : %d" % stats["n_calls"])
    print("events     : %d" % n_events)
    print("trace hash : %s" % h.hexdigest())
    os.unlink(tmp.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
