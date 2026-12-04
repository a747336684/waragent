"""模拟删除的持久化清理回归。"""
from __future__ import annotations

import re

from app.persistence import database
from app.persistence.database import (
    Database,
    SIMULATION_SCOPED_TABLES,
    delete_simulation_scoped_rows,
)


def test_simulation_cleanup_contract_covers_every_schema_owned_table() -> None:
    """迁移新增带 simulation_id 的表时，清理清单必须同步扩大。"""
    ddl_statements = (
        *database._DDL_STATEMENTS,
        database._EXECUTED_COMMANDS_DDL,
        database._COURT_MINUTES_DDL,
    )
    schema_owned_tables: set[str] = set()
    for statement in ddl_statements:
        match = re.search(r"CREATE TABLE IF NOT EXISTS (\w+)", statement)
        if match and "simulation_id" in statement:
            schema_owned_tables.add(match.group(1))
    assert schema_owned_tables == set(SIMULATION_SCOPED_TABLES)


def test_deleting_simulation_scoped_rows_removes_court_audit_records_only() -> None:
    """v2.0 第一步的 executed_commands / court_minutes 不能在删除世界后成为孤儿。"""
    assert {"executed_commands", "court_minutes"} <= set(SIMULATION_SCOPED_TABLES)
    db = Database(":memory:")
    deleted_simulation = "delete-me"
    retained_simulation = "keep-me"

    with db.transaction() as tx:
        for sim_id in (deleted_simulation, retained_simulation):
            tx.execute(
                "INSERT INTO executed_commands "
                "(id, simulation_id, official_command_id, turn, country_id, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"exec-{sim_id}", sim_id, f"official-{sim_id}", 1, "asteria", "{}", "2026-08-09T00:00:00+00:00"),
            )
            tx.execute(
                "INSERT INTO court_minutes "
                "(id, simulation_id, turn, country_id, session_id, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"minute-{sim_id}", sim_id, 1, "asteria", f"session-{sim_id}", "{}", "2026-08-09T00:00:00+00:00"),
            )

        deleted = delete_simulation_scoped_rows(tx, deleted_simulation)
        assert deleted["executed_commands"] == 1
        assert deleted["court_minutes"] == 1
        assert tx.execute(
            "SELECT COUNT(*) FROM executed_commands WHERE simulation_id=?", (deleted_simulation,)
        ).fetchone()[0] == 0
        assert tx.execute(
            "SELECT COUNT(*) FROM court_minutes WHERE simulation_id=?", (deleted_simulation,)
        ).fetchone()[0] == 0
        assert tx.execute(
            "SELECT COUNT(*) FROM executed_commands WHERE simulation_id=?", (retained_simulation,)
        ).fetchone()[0] == 1
        assert tx.execute(
            "SELECT COUNT(*) FROM court_minutes WHERE simulation_id=?", (retained_simulation,)
        ).fetchone()[0] == 1
