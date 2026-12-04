"""施工文档 14.1 DDL + Repository 行为。"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from datetime import datetime, timezone

import pytest

from app.domain.enums import (
    AgentCallStatus,
    EventDomain,
    SimulationStatus,
    TurnPhase,
)
from app.domain.commands import TurnCommandSet
from app.domain.court import (
    MINISTER_SEATS,
    CourtSeat,
    CourtWave,
    RulingDisposition,
    SeatOutcome,
)
from app.domain.court_memos import AdvisoryLimits
from app.domain.court_minutes import CourtMinute, CourtRulingSummary, MemoSummary
from app.domain.events import AgentCall, DomainEvent, EventVisibility, Snapshot
from app.domain.execution import (
    AdvisoryLineReport,
    ExecutionContext,
    ResourceEnvelope,
)
from app.domain.models import Persona, Simulation
from app.persistence.database import Database
from app.persistence.repositories import (
    AgentCallRepo,
    CommandRepo,
    CourtMinuteRepo,
    EventRepo,
    ExecutedCommandRepo,
    IdempotencyRepo,
    SimulationRepo,
    SnapshotRepo,
    TurnRepo,
)
from app.persistence.snapshots import dump_world, load_world
from app.scenarios.loader import load_scenario


SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios",
    "default_world.yaml",
)


# ---------------------------------------------------------------- DDL / PRAGMA
def _fresh_db() -> Database:
    tmp = tempfile.NamedTemporaryFile(prefix="waragent_", suffix=".sqlite", delete=False)
    tmp.close()
    return Database(tmp.name)


def test_ddl_creates_all_14_1_tables():
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            rows = tx.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        names = {r["name"] for r in rows}
        # 施工文档 14.1 列举的 19 张业务表 + 1 张幂等性表
        expected = {
            "simulations",
            "turns",
            "countries",
            "regions",
            "country_turn_states",
            "region_turn_states",
            "relationships",
            "proposals",
            "agreements",
            "wars",
            "fronts",
            "front_deployments",
            "battles",
            "commands",
            "agent_calls",
            "domain_events",
            "country_memories",
            "intel_estimates",
            "snapshots",
            "idempotency_keys",
        }
        assert expected <= names, f"missing tables: {expected - names}"
    finally:
        db.close()


def test_wal_and_foreign_keys_on():
    db = _fresh_db()
    try:
        # WAL 仅适用于文件型 DB
        assert db.pragma("journal_mode").lower() == "wal"
        assert db.pragma("foreign_keys") == "1"
    finally:
        db.close()


# ---------------------------------------------------------------- Snapshot roundtrip
def test_snapshot_roundtrip_preserves_world():
    lr = load_scenario(SCENARIO_PATH)
    scn = lr.scenario
    sim = Simulation(
        id="sim_x",
        scenario_id=scn.scenario_id,
        status=SimulationStatus.CREATED,
        current_turn=0,
        max_turns=10,
        random_seed=42,
        created_at=datetime.now(timezone.utc),
    )
    from app.domain.world import WorldState

    world = WorldState.from_scenario(sim, scn)
    payload = dump_world(world)
    reloaded = load_world(payload)
    assert reloaded.simulation.id == sim.id
    assert len(reloaded.countries) == len(world.countries)
    assert len(reloaded.regions) == len(world.regions)
    # 常量块也必须可回放
    assert reloaded.economy_constants.occupied_yield == scn.economy_constants.occupied_yield
    assert reloaded.politics_constants.crisis_stability == scn.politics_constants.crisis_stability


# ---------------------------------------------------------------- Repositories
def _mk_sim(sim_id: str = "sim1") -> Simulation:
    return Simulation(
        id=sim_id,
        scenario_id="default_world",
        status=SimulationStatus.CREATED,
        current_turn=0,
        max_turns=10,
        random_seed=7,
        created_at=datetime.now(timezone.utc),
    )


def test_simulation_and_snapshot_repos_persist_and_read():
    db = _fresh_db()
    try:
        sim = _mk_sim()
        snap = Snapshot(
            simulation_id=sim.id, turn=0, payload_json="{\"k\":1}",
            created_at=datetime.now(timezone.utc),
        )
        with db.transaction() as tx:
            SimulationRepo.save(tx, sim)
            SnapshotRepo.save(tx, snap)
            TurnRepo.save(tx, sim.id, 0)
        with db.transaction() as tx:
            loaded = SnapshotRepo.load_latest(tx, sim.id)
            assert loaded is not None and loaded.turn == 0
            assert TurnRepo.latest(tx, sim.id) == 0
            assert SimulationRepo.get(tx, sim.id)["status"] == "CREATED"
    finally:
        db.close()


def test_event_repo_saves_and_counts():
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            events = [
                DomainEvent(
                    simulation_id="sim1",
                    turn=1,
                    sequence=i,
                    phase=TurnPhase.UPKEEP,
                    domain=EventDomain.ECONOMY,
                    type="economy.tax_income",
                    description="x",
                    visibility=EventVisibility.public(),
                )
                for i in range(3)
            ]
            EventRepo.save_batch(tx, events)
        with db.transaction() as tx:
            assert EventRepo.count(tx, "sim1") == 3
            listed = EventRepo.list_by_turn(tx, "sim1", 1)
            assert [e.sequence for e in listed] == [0, 1, 2]
    finally:
        db.close()


def test_idempotency_repo_returns_first_response():
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            IdempotencyRepo.save(tx, "sim1", "k1", 1, "{\"turn\":1}")
        with db.transaction() as tx:
            found = IdempotencyRepo.find(tx, "sim1", "k1")
            assert found is not None
            assert found == (1, "{\"turn\":1}")
            assert IdempotencyRepo.find(tx, "sim1", "missing") is None
        # 同一 sim + key 重复插入应失败（主键），保证幂等不被覆盖
        with pytest.raises(sqlite3.IntegrityError):
            with db.transaction() as tx:
                IdempotencyRepo.save(tx, "sim1", "k1", 2, "{\"turn\":2}")
    finally:
        db.close()


def test_agent_call_repo_saves_stub_records():
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            calls = [
                AgentCall.stub_template("sim1", 1, cid)
                for cid in ("asteria", "borea")
            ]
            AgentCallRepo.save_batch(tx, calls)
        with db.transaction() as tx:
            assert AgentCallRepo.count(tx, "sim1") == 2
    finally:
        db.close()


def test_persona_field_present_for_sanity():
    # sanity: 确保 domain 层类型可实例化（字段完整性）
    p = Persona(
        risk_tolerance=0.5,
        diplomatic_style="prudent",
        aggression=0.3,
        honor_commitments=0.7,
    )
    assert p.aggression == 0.3


# ================================================================ Commit 2
# 施工文档 §13.2 / §13.3：朝廷相关的表、列与 Repo。
# 就地迁移与旧快照兼容在 tests/test_court_migration.py。


def _mk_call(
    call_id: str,
    country_id: str,
    seat: CourtSeat | None,
    *,
    turn: int = 1,
    sim_id: str = "sim1",
    wave: CourtWave | None = None,
    session_id: str = "",
) -> AgentCall:
    """造一条可控的调用记录（id 与 created_at 都固定，便于断言排序）。"""
    return AgentCall.stub_template(sim_id, turn, country_id).model_copy(
        update={
            "id": call_id,
            "seat": seat,
            "wave": wave,
            "court_session_id": session_id,
            "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        }
    )


def _mk_context(
    country_id: str,
    *,
    turn: int = 1,
    official_command_id: str = "cmd_official",
) -> ExecutionContext:
    """造一份最小但合法的实际执行上下文。"""
    return ExecutionContext(
        official_command_id=official_command_id,
        effective_command=TurnCommandSet.hold_stub(turn=turn, country_id=country_id),
        resource_envelope=ResourceEnvelope(
            gold_available=100.0,
            manpower_available=50,
            food_available=80.0,
        ),
    )


def _mk_minute(
    country_id: str,
    *,
    turn: int = 1,
    sim_id: str = "sim1",
    minute_id: str | None = None,
    session_id: str = "sess_1",
) -> CourtMinute:
    """造一份最小但合法的朝议纪要。"""
    return CourtMinute(
        id=minute_id or f"minute_{country_id}_{turn}",
        simulation_id=sim_id,
        turn=turn,
        country_id=country_id,
        session_id=session_id,
        memo_summaries=[
            MemoSummary(seat=seat, outcome=SeatOutcome.COMPLETED, urgency=3)
            for seat in MINISTER_SEATS
        ],
        advisory_lines=AdvisoryLimits(),
        ruling=CourtRulingSummary(
            dispositions={seat: RulingDisposition.ADOPTED for seat in MINISTER_SEATS},
            official_command_id="cmd_official",
        ),
        line_report=AdvisoryLineReport(country_id=country_id, turn=max(turn, 1)),
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


def test_migration_adds_court_tables_and_columns() -> None:
    """§13.2：两张新表、agent_calls 三列、两个索引。"""
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            tables = {
                r["name"]
                for r in tx.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            assert {"executed_commands", "court_minutes", "schema_migrations"} <= tables

            columns = {r[1] for r in tx.execute("PRAGMA table_info(agent_calls)")}
            assert {"seat", "wave", "court_session_id"} <= columns

            indexes = {
                r["name"]
                for r in tx.execute("SELECT name FROM sqlite_master WHERE type='index'")
            }
            assert "ix_agent_calls_sim_turn_country_seat" in indexes
            assert "ix_agent_calls_sim_turn_session" in indexes
    finally:
        db.close()


def test_agent_call_repo_persists_seat_wave_and_session() -> None:
    """§13.2：三个新列真的落到列上，而不只是埋在 payload_json 里。"""
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            AgentCallRepo.save_batch(
                tx,
                [
                    _mk_call(
                        "c1",
                        "asteria",
                        CourtSeat.WAR_MINISTER,
                        wave=CourtWave.REQUESTS,
                        session_id="sess_1",
                    )
                ],
            )
        with db.transaction() as tx:
            row = tx.execute(
                "SELECT seat, wave, court_session_id FROM agent_calls WHERE id = ?",
                ("c1",),
            ).fetchone()
            assert row["seat"] == "WAR_MINISTER"
            assert row["wave"] == "REQUESTS"
            assert row["court_session_id"] == "sess_1"
    finally:
        db.close()


def test_agent_call_repo_writes_null_for_legacy_single_leader_rows() -> None:
    """§5.1：旧单领袖记录没有席位，三列写 NULL，不伪造默认席位。"""
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            AgentCallRepo.save_batch(tx, [_mk_call("legacy", "asteria", None)])
        with db.transaction() as tx:
            row = tx.execute(
                "SELECT seat, wave, court_session_id FROM agent_calls WHERE id = ?",
                ("legacy",),
            ).fetchone()
            assert row["seat"] is None
            assert row["wave"] is None
            assert row["court_session_id"] is None
    finally:
        db.close()


def test_agent_call_list_by_turn_orders_by_country_then_seat_order() -> None:
    """§7.4：排序按 country_id + COURT_SEAT_ORDER，不是写入顺序也不是字母序。"""
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            AgentCallRepo.save_batch(
                tx,
                [
                    _mk_call("c4", "borealis", CourtSeat.MONARCH),
                    _mk_call("c2", "asteria", CourtSeat.INTERIOR_MINISTER),
                    _mk_call("c1", "asteria", CourtSeat.WAR_MINISTER),
                    _mk_call("c3", "borealis", CourtSeat.FINANCE_MINISTER),
                ],
            )
        with db.transaction() as tx:
            listed = AgentCallRepo.list_by_turn(tx, "sim1", 1)
        assert [c.id for c in listed] == ["c1", "c2", "c3", "c4"]
        assert [c.seat for c in listed] == [
            CourtSeat.WAR_MINISTER,
            CourtSeat.INTERIOR_MINISTER,
            CourtSeat.FINANCE_MINISTER,
            CourtSeat.MONARCH,
        ]
    finally:
        db.close()


def test_agent_call_list_by_turn_puts_legacy_rows_before_seated_rows() -> None:
    """seat 为 NULL 的旧行排在五席之前，顺序仍然确定。"""
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            AgentCallRepo.save_batch(
                tx,
                [
                    _mk_call("seated", "asteria", CourtSeat.WAR_MINISTER),
                    _mk_call("legacy", "asteria", None),
                ],
            )
        with db.transaction() as tx:
            listed = AgentCallRepo.list_by_turn(tx, "sim1", 1)
        assert [c.id for c in listed] == ["legacy", "seated"]
    finally:
        db.close()


def test_agent_call_list_by_turn_filters_by_seat() -> None:
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            AgentCallRepo.save_batch(
                tx,
                [
                    _mk_call("war_a", "asteria", CourtSeat.WAR_MINISTER),
                    _mk_call("war_b", "borealis", CourtSeat.WAR_MINISTER),
                    _mk_call("fin_a", "asteria", CourtSeat.FINANCE_MINISTER),
                ],
            )
        with db.transaction() as tx:
            war = AgentCallRepo.list_by_turn(tx, "sim1", 1, seat=CourtSeat.WAR_MINISTER)
            monarch = AgentCallRepo.list_by_turn(tx, "sim1", 1, seat=CourtSeat.MONARCH)
        assert [c.id for c in war] == ["war_a", "war_b"]
        assert monarch == []
    finally:
        db.close()


# ---------------------------------------------------------- ExecutedCommandRepo
def test_executed_command_repo_roundtrip() -> None:
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            ExecutedCommandRepo.save_batch(
                tx, "sim1", [_mk_context("borealis"), _mk_context("asteria")]
            )
        with db.transaction() as tx:
            listed = ExecutedCommandRepo.list_by_turn(tx, "sim1", 1)
            single = ExecutedCommandRepo.get_for_country(tx, "sim1", 1, "asteria")
            missing = ExecutedCommandRepo.get_for_country(tx, "sim1", 1, "nowhere")
        # 按 country_id 升序，与写入顺序无关。
        assert [c.effective_command.country_id for c in listed] == [
            "asteria",
            "borealis",
        ]
        assert single is not None
        assert single.official_command_id == "cmd_official"
        assert single.resource_envelope.gold_available == 100.0
        assert missing is None
    finally:
        db.close()


def test_executed_command_repo_is_idempotent_on_retry() -> None:
    """§16.2-7：幂等重试写回相同内容，不得报错也不得变成两行。"""
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            ExecutedCommandRepo.save_batch(tx, "sim1", [_mk_context("asteria")])
        with db.transaction() as tx:
            ExecutedCommandRepo.save_batch(tx, "sim1", [_mk_context("asteria")])
        with db.transaction() as tx:
            total = tx.execute(
                "SELECT COUNT(*) AS n FROM executed_commands WHERE simulation_id = ?",
                ("sim1",),
            ).fetchone()["n"]
        assert total == 1
    finally:
        db.close()


def test_official_and_executed_commands_live_in_separate_tables() -> None:
    """§2.3 / §16.2-6：实际执行命令写入后，官方诏令 payload 一字不变。"""
    db = _fresh_db()
    try:
        official = TurnCommandSet.hold_stub(turn=1, country_id="asteria")
        official_json = official.model_dump_json()
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            CommandRepo.save_batch(tx, "sim1", [official])
            ExecutedCommandRepo.save_batch(tx, "sim1", [_mk_context("asteria")])
        with db.transaction() as tx:
            stored = tx.execute(
                "SELECT payload_json FROM commands "
                "WHERE simulation_id = ? AND turn = ? AND country_id = ?",
                ("sim1", 1, "asteria"),
            ).fetchone()["payload_json"]
            assert CommandRepo.count(tx, "sim1") == 1
            assert len(ExecutedCommandRepo.list_by_turn(tx, "sim1", 1)) == 1
        assert stored == official_json
    finally:
        db.close()


# -------------------------------------------------------------- CourtMinuteRepo
def test_court_minute_repo_roundtrip() -> None:
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            CourtMinuteRepo.save_batch(
                tx, [_mk_minute("borealis"), _mk_minute("asteria")]
            )
        with db.transaction() as tx:
            listed = CourtMinuteRepo.list_by_turn(tx, "sim1", 1)
            single = CourtMinuteRepo.get(tx, "sim1", 1, "asteria")
            missing = CourtMinuteRepo.get(tx, "sim1", 1, "nowhere")
        assert [m.country_id for m in listed] == ["asteria", "borealis"]
        assert single is not None
        assert single.session_id == "sess_1"
        assert len(single.memo_summaries) == len(MINISTER_SEATS)
        assert single.advisory_lines.stability_cost is None
        assert missing is None
    finally:
        db.close()


def test_court_minute_repo_keeps_one_minute_per_turn_and_country() -> None:
    """§13.2 UNIQUE(simulation_id, turn, country_id)：重跑不得产生第二份纪要。"""
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            CourtMinuteRepo.save_batch(tx, [_mk_minute("asteria")])
        with db.transaction() as tx:
            # 同一回合同一国，但主键不同：必须被 UNIQUE 约束收敛成一行。
            CourtMinuteRepo.save_batch(
                tx, [_mk_minute("asteria", minute_id="minute_rerun")]
            )
        with db.transaction() as tx:
            total = tx.execute(
                "SELECT COUNT(*) AS n FROM court_minutes WHERE simulation_id = ?",
                ("sim1",),
            ).fetchone()["n"]
            assert total == 1
            assert len(CourtMinuteRepo.list_by_turn(tx, "sim1", 1)) == 1
    finally:
        db.close()


def test_court_minute_repo_lists_country_history_in_turn_order() -> None:
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            CourtMinuteRepo.save_batch(
                tx,
                [
                    _mk_minute("asteria", turn=3),
                    _mk_minute("asteria", turn=1),
                    _mk_minute("asteria", turn=2),
                    _mk_minute("borealis", turn=1),
                ],
            )
        with db.transaction() as tx:
            history = CourtMinuteRepo.list_for_country(tx, "sim1", "asteria")
        assert [m.turn for m in history] == [1, 2, 3]
    finally:
        db.close()


def test_empty_batches_are_a_no_op() -> None:
    """空批次不得报错，也不得写入任何行。"""
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())
            ExecutedCommandRepo.save_batch(tx, "sim1", [])
            CourtMinuteRepo.save_batch(tx, [])
            AgentCallRepo.save_batch(tx, [])
        with db.transaction() as tx:
            assert ExecutedCommandRepo.list_by_turn(tx, "sim1", 1) == []
            assert CourtMinuteRepo.list_by_turn(tx, "sim1", 1) == []
            assert AgentCallRepo.count(tx, "sim1") == 0
    finally:
        db.close()


def test_transaction_rollback_leaves_no_court_rows() -> None:
    """§16.2-8：写入中途抛异常，朝廷相关的行一行都不得推进。

    故意在 SnapshotRepo 之前抛：如果纪要、实际命令与调用记录不是同一事务，
    就会出现「有纪要但世界没前进」的脏数据。
    """
    db = _fresh_db()
    try:
        with db.transaction() as tx:
            SimulationRepo.save(tx, _mk_sim())

        boom = RuntimeError("injected failure before SnapshotRepo")
        with pytest.raises(RuntimeError):
            with db.transaction() as tx:
                AgentCallRepo.save_batch(
                    tx, [_mk_call("c1", "asteria", CourtSeat.WAR_MINISTER)]
                )
                ExecutedCommandRepo.save_batch(tx, "sim1", [_mk_context("asteria")])
                CourtMinuteRepo.save_batch(tx, [_mk_minute("asteria")])
                raise boom

        with db.transaction() as tx:
            assert AgentCallRepo.count(tx, "sim1") == 0
            assert ExecutedCommandRepo.list_by_turn(tx, "sim1", 1) == []
            assert CourtMinuteRepo.list_by_turn(tx, "sim1", 1) == []
            assert SnapshotRepo.count(tx, "sim1") == 0
            # 模拟本身是上一个已提交事务写的，不应被连坐。
            assert SimulationRepo.get(tx, "sim1") is not None
    finally:
        db.close()
