"""Commit 2 验收：SQLite 就地迁移与旧快照兼容（施工文档 §13.1 / §13.4 / §16.2）。

DoD（§15 Commit 2）：
- 在一份已有 v1.46 SQLite 上原地升级；
- 重复启动迁移无副作用。

v1.46 夹具的构造方式（[自行决断 D-15]）：不手抄一份容易腐烂的 DDL 副本，
而是取当前基线 ``_DDL_STATEMENTS`` 减去 ``schema_migrations``。这一等式成立的
前提是 D-09（基线 DDL 冻结在 v1.46 形状），而 D-09 由本文件第一个用例
``test_baseline_ddl_contains_no_court_artifacts`` 直接看守。两者合起来，既不会因
手抄副本过期而假绿，也不会因有人把朝廷列写进基线而静默失效。
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone

import pytest

from app.domain.enums import SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.persistence import database as database_module
from app.persistence.database import (
    BASELINE_MIGRATION,
    COURT_STEP1_MIGRATION,
    Database,
)
from app.persistence.snapshots import (
    SnapshotFormatError,
    dump_world,
    is_legacy_snapshot,
    load_world,
)
from app.scenarios.loader import load_scenario

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios",
    "default_world.yaml",
)

# §13.2 要求本次迁移产出的 schema 奇点。
_COURT_TABLES = ("executed_commands", "court_minutes")
_COURT_AGENT_CALL_COLUMNS = ("seat", "wave", "court_session_id")
_COURT_INDEXES = (
    "ix_agent_calls_sim_turn_country_seat",
    "ix_agent_calls_sim_turn_session",
)


# ------------------------------------------------------------------- 夹具
def _v146_ddl() -> tuple[str, ...]:
    """返回 v1.46 时的建表语句（即基线 DDL 减去版本表）。

    详见 docs/DECISIONS.md D-15。
    """
    return tuple(
        stmt
        for stmt in database_module._DDL_STATEMENTS
        if "schema_migrations" not in stmt
    )


def _tmp_path() -> str:
    tmp = tempfile.NamedTemporaryFile(
        prefix="waragent_v146_", suffix=".sqlite", delete=False
    )
    tmp.close()
    return tmp.name


def _make_v146_db() -> str:
    """建一份真实的、完全不知道朝廷存在的 v1.46 数据库，返回文件路径。

    故意绕开 :class:`Database`，直接用 sqlite3 建库：否则就是拿新代码验新代码。
    """
    path = _tmp_path()
    conn = sqlite3.connect(path)
    try:
        for stmt in _v146_ddl():
            conn.execute(stmt)
        conn.commit()
    finally:
        conn.close()
    return path


def _schema_fingerprint(path: str) -> tuple[dict[str, list[str]], set[str]]:
    """读出一份库的「表 -> 列名列表」与索引名集合。

    [自行决断 D-11] 比对列集合与索引名，而不是比对 ``sqlite_master.sql`` 原文。
    ``ALTER TABLE ADD COLUMN`` 会改写存储的 DDL 文本，原文比对会把空白与子句顺序
    这种无关差异变成假失败；列集合与索引名才是 DoD 真正关心的东西。
    """
    conn = sqlite3.connect(path)
    try:
        tables = sorted(
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        )
        columns = {
            table: sorted(r[1] for r in conn.execute(f"PRAGMA table_info({table})"))
            for table in tables
        }
        indexes = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        }
        return columns, indexes
    finally:
        conn.close()


def _legacy_payload() -> str:
    """用真实场景造一份不含任何朝廷字段的快照 payload。"""
    scenario = load_scenario(SCENARIO_PATH).scenario
    sim = Simulation(
        id="sim_legacy",
        scenario_id=scenario.scenario_id,
        status=SimulationStatus.CREATED,
        current_turn=0,
        max_turns=10,
        random_seed=42,
        created_at=datetime.now(timezone.utc),
    )
    data = json.loads(dump_world(WorldState.from_scenario(sim, scenario)))
    for key in (
        "courts",
        "deferred_domestic_effects",
        "court_schema_version",
        "court_enabled",
        "court_constants",
    ):
        data.pop(key, None)
    return json.dumps(data)


# ------------------------------------------------------- D-09 基线冻结看守
def test_baseline_ddl_contains_no_court_artifacts() -> None:
    """基线 DDL 必须仍是 v1.46 形状（D-09），否则本文件的升级测试将失去意义。"""
    joined = "\n".join(_v146_ddl())
    for artifact in (*_COURT_TABLES, "court_session_id", *_COURT_INDEXES):
        assert artifact not in joined, f"baseline DDL must not know about {artifact}"

    agent_calls_ddl = next(
        stmt for stmt in _v146_ddl() if "CREATE TABLE IF NOT EXISTS agent_calls" in stmt
    )
    for column in _COURT_AGENT_CALL_COLUMNS:
        assert column not in agent_calls_ddl


def test_v146_fixture_really_lacks_court_schema() -> None:
    """夹具本身必须是一份「不知道朝廷」的库。"""
    path = _make_v146_db()
    try:
        columns, indexes = _schema_fingerprint(path)
        assert "agent_calls" in columns
        assert "schema_migrations" not in columns
        for table in _COURT_TABLES:
            assert table not in columns
        for column in _COURT_AGENT_CALL_COLUMNS:
            assert column not in columns["agent_calls"]
        for index in _COURT_INDEXES:
            assert index not in indexes
    finally:
        os.unlink(path)


# ---------------------------------------------------------------- 就地升级
def test_upgrade_in_place_from_v146_database() -> None:
    """DoD：在一份已有 v1.46 SQLite 上原地升级，不删库重建。"""
    path = _make_v146_db()
    try:
        db = Database(path)
        try:
            assert db.newly_applied_migrations() == [
                BASELINE_MIGRATION,
                COURT_STEP1_MIGRATION,
            ]
            assert db.applied_migrations() == [
                BASELINE_MIGRATION,
                COURT_STEP1_MIGRATION,
            ]
        finally:
            db.close()

        columns, indexes = _schema_fingerprint(path)
        for table in _COURT_TABLES:
            assert table in columns, f"missing table after upgrade: {table}"
        for column in _COURT_AGENT_CALL_COLUMNS:
            assert column in columns["agent_calls"]
        for index in _COURT_INDEXES:
            assert index in indexes, f"missing index after upgrade: {index}"
    finally:
        os.unlink(path)


def test_repeated_startup_has_no_side_effects() -> None:
    """DoD：重复启动迁移无副作用。"""
    path = _make_v146_db()
    try:
        first = Database(path)
        try:
            assert first.newly_applied_migrations() == [
                BASELINE_MIGRATION,
                COURT_STEP1_MIGRATION,
            ]
        finally:
            first.close()
        after_first = _schema_fingerprint(path)

        for _ in range(3):
            again = Database(path)
            try:
                # 本次什么都没做。
                assert again.newly_applied_migrations() == []
                assert again.applied_migrations() == [
                    BASELINE_MIGRATION,
                    COURT_STEP1_MIGRATION,
                ]
            finally:
                again.close()
            assert _schema_fingerprint(path) == after_first

        # 版本行不得重复追加。
        conn = sqlite3.connect(path)
        try:
            total = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
            assert total == 2
        finally:
            conn.close()
    finally:
        os.unlink(path)


def test_upgraded_schema_matches_a_freshly_created_database() -> None:
    """升级路径与全新建库路径必须归于同一份 schema（D-09 的直接回报）。"""
    upgraded_path = _make_v146_db()
    fresh_path = _tmp_path()
    try:
        upgraded = Database(upgraded_path)
        upgraded.close()
        fresh = Database(fresh_path)
        fresh.close()
        assert _schema_fingerprint(upgraded_path) == _schema_fingerprint(fresh_path)
    finally:
        os.unlink(upgraded_path)
        os.unlink(fresh_path)


def test_existing_v146_rows_survive_the_upgrade() -> None:
    """旧行不得丢失，且三个新列对旧行为 NULL（§5.1 旧单领袖记录仍可读）。"""
    path = _make_v146_db()
    try:
        conn = sqlite3.connect(path)
        try:
            conn.execute(
                "INSERT INTO agent_calls "
                "(id, simulation_id, turn, country_id, status, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "call_legacy",
                    "sim_legacy",
                    1,
                    "asteria",
                    "OK",
                    '{"legacy": true}',
                    "2026-01-01T00:00:00+00:00",
                ),
            )
            conn.commit()
        finally:
            conn.close()

        db = Database(path)
        db.close()

        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                "SELECT * FROM agent_calls WHERE id = ?", ("call_legacy",)
            ).fetchone()
            assert row is not None, "the legacy row was lost during migration"
            assert row["country_id"] == "asteria"
            assert row["payload_json"] == '{"legacy": true}'
            for column in _COURT_AGENT_CALL_COLUMNS:
                assert row[column] is None
        finally:
            conn.close()
    finally:
        os.unlink(path)


def test_failed_migration_rolls_back_the_whole_batch() -> None:
    """一段迁移失败时不得留下半份 schema，也不得留下版本行。"""

    def _boom(conn: sqlite3.Connection) -> None:
        raise sqlite3.DatabaseError("injected migration failure")

    path = _make_v146_db()
    original = database_module._MIGRATIONS
    try:
        # 保留真实的 0002，再追加一段必失败的 0003：如果回滚只回到单条迁移粒度，
        # 0002 的表会残留下来，本用例就会发现。
        database_module._MIGRATIONS = (
            (COURT_STEP1_MIGRATION, database_module._migrate_0002_court_step1),
            ("0003_injected_failure", _boom),
        )
        with pytest.raises(sqlite3.DatabaseError):
            Database(path)

        conn = sqlite3.connect(path)
        try:
            names = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            for table in _COURT_TABLES:
                assert table not in names, f"{table} survived a rolled-back migration"
            versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
            assert versions == [], f"version rows survived a rollback: {versions}"
            columns = {r[1] for r in conn.execute("PRAGMA table_info(agent_calls)")}
            for column in _COURT_AGENT_CALL_COLUMNS:
                assert column not in columns
        finally:
            conn.close()
    finally:
        database_module._MIGRATIONS = original
        os.unlink(path)


def test_migration_recovers_after_a_failed_attempt() -> None:
    """失败一次之后，修好再启动必须能完整升级（不会卡在半途状态）。"""

    def _boom(conn: sqlite3.Connection) -> None:
        raise sqlite3.DatabaseError("injected migration failure")

    path = _make_v146_db()
    original = database_module._MIGRATIONS
    try:
        database_module._MIGRATIONS = (
            (COURT_STEP1_MIGRATION, database_module._migrate_0002_court_step1),
            ("0003_injected_failure", _boom),
        )
        with pytest.raises(sqlite3.DatabaseError):
            Database(path)
    finally:
        database_module._MIGRATIONS = original

    try:
        db = Database(path)
        try:
            assert db.applied_migrations() == [
                BASELINE_MIGRATION,
                COURT_STEP1_MIGRATION,
            ]
        finally:
            db.close()
        columns, _ = _schema_fingerprint(path)
        for table in _COURT_TABLES:
            assert table in columns
    finally:
        os.unlink(path)


# ------------------------------------------------------------- §13.4 旧快照
def test_legacy_snapshot_is_detected() -> None:
    assert is_legacy_snapshot(_legacy_payload()) is True


def test_current_snapshot_is_not_flagged_as_legacy() -> None:
    scenario = load_scenario(SCENARIO_PATH).scenario
    sim = Simulation(
        id="sim_now",
        scenario_id=scenario.scenario_id,
        status=SimulationStatus.CREATED,
        current_turn=0,
        max_turns=10,
        random_seed=1,
        created_at=datetime.now(timezone.utc),
    )
    payload = dump_world(WorldState.from_scenario(sim, scenario))
    assert is_legacy_snapshot(payload) is False


def test_legacy_snapshot_loads_with_court_fields_backfilled() -> None:
    """§13.4：旧快照必须仍可反序列化，并以兼容模式运行。"""
    world = load_world(_legacy_payload())
    assert world.courts == {}
    assert world.deferred_domestic_effects == []
    assert world.court_schema_version == 0
    # 兼容模式（§17.1）：旧存档绝不能自己把朝廷打开。
    assert world.court_enabled is False
    assert world.court_constants is None
    # 旧快照的本体内容不得因回填而丢失。
    assert world.simulation.id == "sim_legacy"
    assert len(world.countries) > 0


def test_backfill_does_not_rewrite_the_stored_json() -> None:
    """回填只在内存发生；历史快照 JSON 不得被就地修改。"""
    payload = _legacy_payload()
    before = payload
    load_world(payload)
    assert payload == before
    assert "courts" not in json.loads(payload)


def test_repeated_loads_do_not_share_mutable_defaults() -> None:
    """两次加载得到的容器必须是各自独立的对象。"""
    payload = _legacy_payload()
    first = load_world(payload)
    second = load_world(payload)
    assert first.courts is not second.courts
    assert first.deferred_domestic_effects is not second.deferred_domestic_effects


def test_invalid_snapshot_json_raises_a_clear_error() -> None:
    """外部输入必须校验，不得静默吞掉（代码质量硬性要求）。"""
    with pytest.raises(SnapshotFormatError):
        load_world("not json at all")
    with pytest.raises(SnapshotFormatError):
        load_world("[1, 2, 3]")
    with pytest.raises(SnapshotFormatError):
        is_legacy_snapshot("{oops")
    # SnapshotFormatError 仍是 ValueError，旧调用方的异常处理不会失效。
    assert issubclass(SnapshotFormatError, ValueError)
