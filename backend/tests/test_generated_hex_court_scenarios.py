"""随机六边形预设的 v2.0 第一步朝廷回归。

浏览器生成器是这些场景的唯一源头；本测试直接读取提交到前端的 JSON 快照，
再走真实 loader 与 WorldState 初始化，防止随机世界悄悄回退到旧单领袖路径。
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.agents.seat_persona_text import BELIEF_TEXT, TEMPERAMENT_TEXT
from app.domain.constants import court_constants_v1
from app.domain.court import COURT_SEAT_ORDER, CourtSeat
from app.domain.enums import SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.turn_orchestrator import TurnOrchestrator
from app.persistence.database import Database
from app.scenarios.loader import load_scenario_dict

REPO_ROOT = Path(__file__).resolve().parents[2]
PRESET_DIR = REPO_ROOT / "frontend" / "src" / "features" / "setup" / "hexPresetSnapshots"
PRESET_PATHS = tuple(sorted(PRESET_DIR.glob("hex_*.json")))


def test_all_generated_hex_presets_enable_and_materialize_court_step1() -> None:
    """每套内置随机布局都必须通过场景校验并初始化成完整五席状态。"""
    assert len(PRESET_PATHS) == 5, "预设清单变化时请同步更新本测试"
    base_constants = court_constants_v1().model_dump(mode="json")

    for path in PRESET_PATHS:
        raw = json.loads(path.read_text(encoding="utf-8"))
        result = load_scenario_dict(raw)
        scenario = result.scenario
        assert scenario.court_enabled is True, path.name
        assert scenario.court_constants is not None, path.name
        expected_constants = json.loads(json.dumps(base_constants))
        expected_constants["personnel"]["tenure_turns_by_seat"]["MONARCH"] = int(scenario.max_turns) + 1
        assert scenario.court_constants.model_dump(mode="json") == expected_constants, path.name
        assert (
            scenario.court_constants.personnel.tenure_turns_by_seat[CourtSeat.MONARCH]
            > int(scenario.max_turns)
        ), path.name
        assert set(scenario.courts) == {country.id for country in scenario.countries}, path.name

        simulation = Simulation(
            id=f"court-preset-{scenario.scenario_id}",
            scenario_id=scenario.scenario_id,
            status=SimulationStatus.CREATED,
            current_turn=0,
            max_turns=int(scenario.max_turns or 50),
            random_seed=scenario.random_seed,
        )
        world = WorldState.from_scenario(simulation, scenario)
        assert world.court_enabled is True, path.name
        assert set(world.courts) == set(world.countries), path.name

        all_person_ids: set[str] = set()
        for country in scenario.countries:
            seed = scenario.courts[country.id]
            state = world.courts[country.id]
            assert set(seed.seats) == set(COURT_SEAT_ORDER), (path.name, country.id)
            assert set(seed.candidate_pool) == set(COURT_SEAT_ORDER), (path.name, country.id)
            assert set(state.seats) == set(COURT_SEAT_ORDER), (path.name, country.id)

            for seat in COURT_SEAT_ORDER:
                incumbent = seed.seats[seat]
                assert incumbent.eligible_seat is seat, (path.name, country.id, seat)
                assert incumbent.person_id not in all_person_ids, (path.name, incumbent.person_id)
                all_person_ids.add(incumbent.person_id)
                if seat is CourtSeat.MONARCH:
                    assert incumbent.monarch_persona == country.persona, (path.name, country.id)

                tenure = scenario.court_constants.personnel.tenure_turns_by_seat[seat]
                # 正常任期内所有换届 + 一位失职冗余候补，不会在 50 回合上限内耗尽。
                required_candidates = int(scenario.max_turns or 50) // tenure + 1
                candidates = seed.candidate_pool[seat]
                assert len(candidates) >= required_candidates, (path.name, country.id, seat)
                # 随机候补必须只使用提示词词典中可自然语言化的键/标签，不能悄悄退化为
                # "有自己的看法" 这类兜底文案。
                for person in [incumbent, *candidates]:
                    assert all(belief.key in BELIEF_TEXT for belief in person.persona.beliefs)
                    assert all(tag in TEMPERAMENT_TEXT for tag in person.persona.temperament_tags)
                for candidate in candidates:
                    assert candidate.eligible_seat is seat, (path.name, country.id, seat)
                    assert candidate.person_id not in all_person_ids, (path.name, candidate.person_id)
                    all_person_ids.add(candidate.person_id)

                assert state.seats[seat].incumbent.person_id == incumbent.person_id
                assert len(state.candidate_pool[seat]) == len(candidates)


def _hold_transport(method, url, headers, body, timeout):
    """无网络桩：大臣会如实走称病/修复路径，君主能裁决 HOLD。"""
    response = {
        "choices": [{"message": {"content": "<DECISION>\\nMAIN_ACTION: HOLD\\n</DECISION>"}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
    }
    return 200, {}, json.dumps(response).encode("utf-8")


def test_generated_hex_world_runs_all_five_logical_seats_on_first_turn() -> None:
    """随机世界首回合必须产生每国五席逻辑记录，而非退回旧单领袖调用。"""
    raw = json.loads((PRESET_DIR / "hex_small.json").read_text(encoding="utf-8"))
    scenario = load_scenario_dict(raw).scenario
    db_file = tempfile.NamedTemporaryFile(prefix="waragent_generated_court_", suffix=".sqlite", delete=False)
    db_file.close()
    db = Database(db_file.name)
    try:
        gateway = LlmGateway(LlmConfig(transport_retries=0), transport=_hold_transport)
        orchestrator = TurnOrchestrator(db, gateway=gateway)
        simulation = orchestrator.bootstrap(scenario, random_seed=scenario.random_seed, max_turns=2)
        result = orchestrator.advance(simulation.id, expected_turn=0, idempotency_key="generated-court-0")
        assert result.turn == 1

        with db.transaction() as tx:
            rows = tx.execute(
                "SELECT country_id, seat FROM agent_calls WHERE simulation_id=? AND turn=1",
                (simulation.id,),
            ).fetchall()
            minute_count = tx.execute(
                "SELECT COUNT(*) FROM court_minutes WHERE simulation_id=? AND turn=1",
                (simulation.id,),
            ).fetchone()[0]

        expected_pairs = {(country.id, seat.value) for country in scenario.countries for seat in COURT_SEAT_ORDER}
        observed_pairs = {(str(row["country_id"]), str(row["seat"])) for row in rows}
        assert observed_pairs == expected_pairs
        assert minute_count == len(scenario.countries)
    finally:
        db.close()
        Path(db_file.name).unlink(missing_ok=True)
