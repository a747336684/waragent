"""SQLite WAL + DDL 封装（施工文档 §14.1 全部 19 张业务表 + idempotency_keys）。

本步使用标准库 sqlite3（沙盒无 SQLAlchemy）；域名层仍不与 SQL 耦合（只用 repository）。
契约：
- 启用 WAL + foreign_keys
- transaction() 提供上下文管理器：成功 COMMIT，异常 ROLLBACK
- row_factory=sqlite3.Row，所有返回行可按名访问
"""
from __future__ import annotations

import contextlib
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Callable, Iterator

# --- 14.1 DDL ------------------------------------------------------------------
_DDL_STATEMENTS: tuple[str, ...] = (
    # 业务表
    """CREATE TABLE IF NOT EXISTS simulations (
        id TEXT PRIMARY KEY,
        scenario_id TEXT NOT NULL,
        status TEXT NOT NULL,
        current_turn INTEGER NOT NULL,
        max_turns INTEGER NOT NULL,
        random_seed INTEGER NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS turns (
        simulation_id TEXT NOT NULL,
        turn INTEGER NOT NULL,
        finished_at TEXT NOT NULL,
        PRIMARY KEY (simulation_id, turn),
        FOREIGN KEY (simulation_id) REFERENCES simulations(id)
    )""",
    """CREATE TABLE IF NOT EXISTS countries (
        simulation_id TEXT NOT NULL,
        id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, id)
    )""",
    """CREATE TABLE IF NOT EXISTS regions (
        simulation_id TEXT NOT NULL,
        id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, id)
    )""",
    """CREATE TABLE IF NOT EXISTS country_turn_states (
        simulation_id TEXT NOT NULL,
        turn INTEGER NOT NULL,
        country_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, turn, country_id)
    )""",
    """CREATE TABLE IF NOT EXISTS region_turn_states (
        simulation_id TEXT NOT NULL,
        turn INTEGER NOT NULL,
        region_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, turn, region_id)
    )""",
    """CREATE TABLE IF NOT EXISTS relationships (
        simulation_id TEXT NOT NULL,
        country_a TEXT NOT NULL,
        country_b TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, country_a, country_b)
    )""",
    """CREATE TABLE IF NOT EXISTS proposals (
        simulation_id TEXT NOT NULL,
        id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, id)
    )""",
    """CREATE TABLE IF NOT EXISTS agreements (
        simulation_id TEXT NOT NULL,
        id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, id)
    )""",
    """CREATE TABLE IF NOT EXISTS wars (
        simulation_id TEXT NOT NULL,
        id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, id)
    )""",
    """CREATE TABLE IF NOT EXISTS fronts (
        simulation_id TEXT NOT NULL,
        id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, id)
    )""",
    """CREATE TABLE IF NOT EXISTS front_deployments (
        simulation_id TEXT NOT NULL,
        front_id TEXT NOT NULL,
        country_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, front_id, country_id)
    )""",
    """CREATE TABLE IF NOT EXISTS battles (
        simulation_id TEXT NOT NULL,
        id TEXT NOT NULL,
        turn INTEGER NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, id)
    )""",
    """CREATE TABLE IF NOT EXISTS commands (
        simulation_id TEXT NOT NULL,
        turn INTEGER NOT NULL,
        country_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        frozen_at TEXT NOT NULL,
        PRIMARY KEY (simulation_id, turn, country_id)
    )""",
    """CREATE TABLE IF NOT EXISTS agent_calls (
        id TEXT PRIMARY KEY,
        simulation_id TEXT NOT NULL,
        turn INTEGER NOT NULL,
        country_id TEXT NOT NULL,
        status TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS domain_events (
        id TEXT PRIMARY KEY,
        simulation_id TEXT NOT NULL,
        turn INTEGER NOT NULL,
        sequence INTEGER NOT NULL,
        phase TEXT NOT NULL,
        domain TEXT NOT NULL,
        type TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS country_memories (
        simulation_id TEXT NOT NULL,
        country_id TEXT NOT NULL,
        source_event_id TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, country_id, source_event_id)
    )""",
    """CREATE TABLE IF NOT EXISTS intel_estimates (
        simulation_id TEXT NOT NULL,
        observer_country_id TEXT NOT NULL,
        subject_type TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        metric TEXT NOT NULL,
        observed_turn INTEGER NOT NULL,
        payload_json TEXT NOT NULL,
        PRIMARY KEY (simulation_id, observer_country_id, subject_type, subject_id, metric, observed_turn)
    )""",
    """CREATE TABLE IF NOT EXISTS snapshots (
        simulation_id TEXT NOT NULL,
        turn INTEGER NOT NULL,
        payload_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (simulation_id, turn)
    )""",
    # 幂等性补充表
    """CREATE TABLE IF NOT EXISTS idempotency_keys (
        simulation_id TEXT NOT NULL,
        key TEXT NOT NULL,
        turn INTEGER NOT NULL,
        response_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (simulation_id, key)
    )""",
    # 上帝事件队列表（Step 9）
    """CREATE TABLE IF NOT EXISTS god_event_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        simulation_id TEXT NOT NULL,
        template TEXT NOT NULL,
        target_ids_json TEXT NOT NULL,
        magnitude TEXT NOT NULL,
        scheduled_turn INTEGER NOT NULL,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS ix_god_events_sim_turn ON god_event_queue(simulation_id, scheduled_turn)",
    # 常用索引（适度，不为后续步骤过度建索引）
    "CREATE INDEX IF NOT EXISTS ix_events_sim_turn ON domain_events(simulation_id, turn, sequence)",
    "CREATE INDEX IF NOT EXISTS ix_agent_calls_sim_turn ON agent_calls(simulation_id, turn)",
    "CREATE INDEX IF NOT EXISTS ix_snapshots_sim ON snapshots(simulation_id, turn)",
    # §13.1：版本表。它本身属于基线 DDL（否则无处记录第一条版本）。
    """CREATE TABLE IF NOT EXISTS schema_migrations (
        version TEXT PRIMARY KEY,
        applied_at TEXT NOT NULL
    )""",
)


# --- 13.1 Migration mechanism --------------------------------------------------
# 施工文档 §13.1：本文件原先只有建表 DDL。此处引入 schema_migrations 版本表，
# 并以幂等迁移 0002_court_step1 就地升级已有 v1.46 数据库，不要求用户删库重建。
#
# [自行决断 D-09] 基线 DDL 冻结在 v1.46 形状：服务于五席朝廷的新表与新列一律不写进
# _DDL_STATEMENTS，只由 0002_court_step1 引入。这样「全新建库」与「旧库升级」走同一
# 段迁移代码，两者最终 schema 必然一致，DoD「在一份已有 v1.46 SQLite 上原地升级」
# 才真正可证。详见 docs/DECISIONS.md D-09。

BASELINE_MIGRATION = "0001_baseline"
COURT_STEP1_MIGRATION = "0002_court_step1"

# §13.2：官方诏令留在 commands 表，实际执行命令另建一表，两者不互相覆写。
_EXECUTED_COMMANDS_DDL = """CREATE TABLE IF NOT EXISTS executed_commands (
    id TEXT PRIMARY KEY,
    simulation_id TEXT NOT NULL,
    official_command_id TEXT NOT NULL,
    turn INTEGER NOT NULL,
    country_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(simulation_id, turn, country_id)
)"""

# §13.2：朝议纪要是审计投影，不反向驱动结算。
_COURT_MINUTES_DDL = """CREATE TABLE IF NOT EXISTS court_minutes (
    id TEXT PRIMARY KEY,
    simulation_id TEXT NOT NULL,
    turn INTEGER NOT NULL,
    country_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(simulation_id, turn, country_id)
)"""

# §13.2：agent_calls 三个可空新列。payload_json 仍为完整权威载荷，列只作查询键。
_AGENT_CALL_COURT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("seat", "TEXT"),
    ("wave", "TEXT"),
    ("court_session_id", "TEXT"),
)

_COURT_STEP1_INDEXES: tuple[str, ...] = (
    # §13.2 明列的两个索引。
    "CREATE INDEX IF NOT EXISTS ix_agent_calls_sim_turn_country_seat "
    "ON agent_calls(simulation_id, turn, country_id, seat)",
    "CREATE INDEX IF NOT EXISTS ix_agent_calls_sim_turn_session "
    "ON agent_calls(simulation_id, turn, court_session_id)",
    # 两张新表的回合查询索引（§13.3 Repo 的 list_by_turn 直接依赖）。
    "CREATE INDEX IF NOT EXISTS ix_executed_commands_sim_turn "
    "ON executed_commands(simulation_id, turn)",
    "CREATE INDEX IF NOT EXISTS ix_court_minutes_sim_turn "
    "ON court_minutes(simulation_id, turn)",
)


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """读取一张表的现有列名集合。

    输入：已打开的连接与表名；表名只允许来自本模块常量，不接受外部输入。
    输出：列名集合；表不存在时为空集合。
    异常：sqlite3.DatabaseError 向上抛出，不吞掉。
    """
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r[1]) for r in rows}


def _migrate_0002_court_step1(conn: sqlite3.Connection) -> None:
    """§13.2：新增 executed_commands / court_minutes 两表、agent_calls 三列与索引。

    输入：处于写事务中的连接。
    输出：无。
    异常：agent_calls 缺失时抛 sqlite3.DatabaseError；其余 SQL 错误向上抛出，
          由 :meth:`Database._run_migrations` 回滚整段迁移。
    幂等：表与索引用 IF NOT EXISTS；列先查 PRAGMA table_info 再 ALTER。
    """
    conn.execute(_EXECUTED_COMMANDS_DDL)
    conn.execute(_COURT_MINUTES_DDL)

    existing = _table_columns(conn, "agent_calls")
    if not existing:
        raise sqlite3.DatabaseError(
            "migration 0002_court_step1 requires table agent_calls to exist; "
            "the baseline schema was not created"
        )
    for column, decl in _AGENT_CALL_COURT_COLUMNS:
        if column not in existing:
            # ALTER TABLE ... ADD COLUMN 不支持 IF NOT EXISTS，故靠上面的列集合守卫。
            conn.execute(f"ALTER TABLE agent_calls ADD COLUMN {column} {decl}")

    for stmt in _COURT_STEP1_INDEXES:
        conn.execute(stmt)


# 按版本号升序排列；新增迁移一律追加在末尾，不得修改已发布条目。
_MIGRATIONS: tuple[tuple[str, Callable[[sqlite3.Connection], None]], ...] = (
    (COURT_STEP1_MIGRATION, _migrate_0002_court_step1),
)


# 所有带 simulation_id 的业务表（simulations / schema_migrations 本身除外）。
# 清单与本模块 DDL 同处，避免 API 端新增删除路径时遗漏迁移引入的审计表。
SIMULATION_SCOPED_TABLES: tuple[str, ...] = (
    "god_event_queue",
    "idempotency_keys",
    "snapshots",
    "intel_estimates",
    "country_memories",
    "domain_events",
    "agent_calls",
    "executed_commands",
    "court_minutes",
    "commands",
    "battles",
    "front_deployments",
    "fronts",
    "wars",
    "agreements",
    "proposals",
    "relationships",
    "region_turn_states",
    "country_turn_states",
    "regions",
    "countries",
    "turns",
)


def delete_simulation_scoped_rows(conn: sqlite3.Connection, simulation_id: str) -> dict[str, int]:
    """删除一个模拟在全部业务表中的历史记录，返回实际删除行数。

    调用方负责先确认 simulations 主记录存在，并在同一事务中删除该主记录；
    此函数只处理有 ``simulation_id`` 的从属数据。表名来自本模块常量，不接受
    外部输入，因此拼接 SQL 不会扩大成注入面。
    """
    deleted: dict[str, int] = {}
    for table in SIMULATION_SCOPED_TABLES:
        cursor = conn.execute(f"DELETE FROM {table} WHERE simulation_id=?", (simulation_id,))
        count = cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0
        if count:
            deleted[table] = count
    return deleted


class Database:
    """轻量 sqlite3 包装；单进程内多实例读写。"""

    def __init__(self, path: str) -> None:
        self._path = path
        # check_same_thread=False：允许 TurnOrchestrator 在同一实例跨线程使用（依靠外部锁保证跈雷）
        # isolation_level=None：新版 sqlite3 默认自动 begin；本封装手动控制事务
        self._conn = sqlite3.connect(
            path, isolation_level=None, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        # 单个 sqlite 连接会被 FastAPI 的多个工作线程共享；事务必须串行化。
        self._tx_lock = threading.RLock()
        # 首次启动 PRAGMA
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._create_schema()
        # §13.1：建表之后立即跑迁移。对新库与旧库是同一段代码。
        self._newly_applied: tuple[str, ...] = self._run_migrations()

    def _create_schema(self) -> None:
        for stmt in _DDL_STATEMENTS:
            self._conn.execute(stmt)

    # ------------------------------------------------------------ 13.1 migrations
    def _run_migrations(self) -> tuple[str, ...]:
        """按版本顺序执行尚未应用的迁移（施工文档 §13.1）。

        输入：无（使用实例连接）。
        输出：本次真正执行的版本号元组；重复启动时为空元组。
        异常：任一迁移失败则整段 ROLLBACK 并向上抛出，不会留下半份 schema；
              版本行与 schema 变更在同一事务内，不会出现「已记录但未执行」。
        """
        applied: list[str] = []
        with self._tx_lock:
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                done = {
                    str(row["version"])
                    for row in conn.execute("SELECT version FROM schema_migrations")
                }
                # 旧 v1.46 库没有版本表，补登基线行，使后续迁移有一个确定的起点。
                if BASELINE_MIGRATION not in done:
                    self._record_migration(conn, BASELINE_MIGRATION)
                    done.add(BASELINE_MIGRATION)
                    applied.append(BASELINE_MIGRATION)
                for version, run in _MIGRATIONS:
                    if version in done:
                        continue
                    run(conn)
                    self._record_migration(conn, version)
                    applied.append(version)
            except Exception:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")
        return tuple(applied)

    @staticmethod
    def _record_migration(conn: sqlite3.Connection, version: str) -> None:
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, datetime.now(timezone.utc).isoformat()),
        )

    def applied_migrations(self) -> list[str]:
        """返回数据库中已记录的迁移版本号（升序）。

        输入：无。输出：版本号列表。异常：sqlite3.DatabaseError 向上抛出。
        """
        rows = self._conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version ASC"
        ).fetchall()
        return [str(r["version"]) for r in rows]

    def newly_applied_migrations(self) -> list[str]:
        """返回本次构造时真正执行的迁移版本号。

        输入：无。输出：版本号列表；对已升级过的库重复启动应为空列表。
        异常：无。
        """
        return list(self._newly_applied)

    def pragma(self, name: str) -> str:
        row = self._conn.execute(f"PRAGMA {name}").fetchone()
        if row is None:
            return ""
        # sqlite3.Row 返回单列时可以索引 0
        return str(row[0])

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """包括读在内的单一事务上下文。异常 → ROLLBACK，正常 → COMMIT。"""
        # sqlite3.Connection 不支持并发事务。持锁覆盖整个上下文，避免并发请求
        # 在同一连接上重复 BEGIN 而触发 “cannot start a transaction within a transaction”。
        with self._tx_lock:
            conn = self._conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except Exception:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    def close(self) -> None:
        self._conn.close()


__all__ = ["Database", "SIMULATION_SCOPED_TABLES", "delete_simulation_scoped_rows"]
