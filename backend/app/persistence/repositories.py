"""施工文档 §14.1 表的 repository 集合。

- 领域层不得意识 SQL，仅通过本层接口读写。
- 本步（Step 3）：建全部 §14.1 DDL + 主要业务表的 count()/save。其余业务表（wars/fronts
  /battles/intel_estimates/country_memories/relationships/*_turn_states） 仅存在 DDL，具体
  写入在后续步骤接入（Step 6/7/8）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Iterable, Optional

from app.domain.commands import TurnCommandSet
from app.domain.court import COURT_SEAT_ORDER, CourtSeat
from app.domain.court_minutes import CourtMinute
from app.domain.events import AgentCall, DomainEvent, Snapshot
from app.domain.execution import ExecutionContext
from app.domain.models import Simulation


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _seat_rank_sql(column: str = "seat") -> str:
    """构造按 COURT_SEAT_ORDER 排序的 SQL CASE 表达式（施工文档 §7.4 稳定排序）。

    输入：列名；只允许本模块内的字面量，不接受外部输入。
    输出：可直接嵌入 ORDER BY 的 CASE 表达式。
    异常：无。

    [自行决断 D-05] 席位顺序按契约 COURT_SEAT_ORDER，而不是字母序；
    旧单领袖记录 seat 为 NULL，排在五席之前，保证旧行相对顺序不受本次升级影响。
    枚举值来自本仓库定义的 CourtSeat，不存在注入面。
    """
    whens = " ".join(
        f"WHEN '{seat.value}' THEN {index}"
        for index, seat in enumerate(COURT_SEAT_ORDER)
    )
    return f"CASE {column} {whens} ELSE -1 END"


# ---------------------------------------------------------------- Simulation
class SimulationRepo:
    @staticmethod
    def save(tx: sqlite3.Connection, sim: Simulation) -> None:
        tx.execute(
            "INSERT OR REPLACE INTO simulations "
            "(id, scenario_id, status, current_turn, max_turns, random_seed, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                sim.id,
                sim.scenario_id,
                sim.status.value,
                sim.current_turn,
                sim.max_turns,
                sim.random_seed,
                _iso(sim.created_at),
            ),
        )

    @staticmethod
    def get(tx: sqlite3.Connection, sim_id: str) -> Optional[dict]:
        row = tx.execute("SELECT * FROM simulations WHERE id = ?", (sim_id,)).fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------- Turn
class TurnRepo:
    @staticmethod
    def save(tx: sqlite3.Connection, sim_id: str, turn: int) -> None:
        tx.execute(
            "INSERT OR REPLACE INTO turns (simulation_id, turn, finished_at) VALUES (?, ?, ?)",
            (sim_id, turn, _iso(datetime.now(timezone.utc))),
        )

    @staticmethod
    def latest(tx: sqlite3.Connection, sim_id: str) -> Optional[int]:
        row = tx.execute(
            "SELECT MAX(turn) AS mx FROM turns WHERE simulation_id = ?", (sim_id,)
        ).fetchone()
        if row is None:
            return None
        mx = row["mx"]
        return None if mx is None else int(mx)


# ---------------------------------------------------------------- Snapshot
class SnapshotRepo:
    @staticmethod
    def save(tx: sqlite3.Connection, snap: Snapshot) -> None:
        tx.execute(
            "INSERT OR REPLACE INTO snapshots "
            "(simulation_id, turn, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (snap.simulation_id, snap.turn, snap.payload_json, _iso(snap.created_at)),
        )

    @staticmethod
    def load_latest(tx: sqlite3.Connection, sim_id: str) -> Optional[Snapshot]:
        row = tx.execute(
            "SELECT simulation_id, turn, payload_json, created_at FROM snapshots "
            "WHERE simulation_id = ? ORDER BY turn DESC LIMIT 1",
            (sim_id,),
        ).fetchone()
        if not row:
            return None
        return Snapshot(
            simulation_id=row["simulation_id"],
            turn=int(row["turn"]),
            payload_json=row["payload_json"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    @staticmethod
    def load(tx: sqlite3.Connection, sim_id: str, turn: int) -> Optional[Snapshot]:
        row = tx.execute(
            "SELECT simulation_id, turn, payload_json, created_at FROM snapshots "
            "WHERE simulation_id = ? AND turn = ?",
            (sim_id, turn),
        ).fetchone()
        if not row:
            return None
        return Snapshot(
            simulation_id=row["simulation_id"],
            turn=int(row["turn"]),
            payload_json=row["payload_json"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    @staticmethod
    def count(tx: sqlite3.Connection, sim_id: str) -> int:
        row = tx.execute(
            "SELECT COUNT(*) AS n FROM snapshots WHERE simulation_id = ?", (sim_id,)
        ).fetchone()
        return int(row["n"])


# ---------------------------------------------------------------- Event
class EventRepo:
    @staticmethod
    def save_batch(tx: sqlite3.Connection, events: Iterable[DomainEvent]) -> None:
        rows = [
            (
                e.id,
                e.simulation_id,
                e.turn,
                e.sequence,
                e.phase.value,
                e.domain.value,
                e.type,
                e.model_dump_json(),
                _iso(e.created_at),
            )
            for e in events
        ]
        if not rows:
            return
        tx.executemany(
            "INSERT INTO domain_events "
            "(id, simulation_id, turn, sequence, phase, domain, type, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )

    @staticmethod
    def count(tx: sqlite3.Connection, sim_id: str) -> int:
        row = tx.execute(
            "SELECT COUNT(*) AS n FROM domain_events WHERE simulation_id = ?", (sim_id,)
        ).fetchone()
        return int(row["n"])

    @staticmethod
    def list_by_turn(
        tx: sqlite3.Connection, sim_id: str, turn: int
    ) -> list[DomainEvent]:
        rows = tx.execute(
            "SELECT payload_json FROM domain_events "
            "WHERE simulation_id = ? AND turn = ? ORDER BY sequence ASC",
            (sim_id, turn),
        ).fetchall()
        return [DomainEvent.model_validate_json(r["payload_json"]) for r in rows]


# ---------------------------------------------------------------- Command
class CommandRepo:
    @staticmethod
    def save_batch(
        tx: sqlite3.Connection, sim_id: str, commands: Iterable[TurnCommandSet]
    ) -> None:
        frozen_at = _iso(datetime.now(timezone.utc))
        rows = [
            (sim_id, c.turn, c.country_id, c.model_dump_json(), frozen_at)
            for c in commands
        ]
        if not rows:
            return
        tx.executemany(
            "INSERT OR REPLACE INTO commands "
            "(simulation_id, turn, country_id, payload_json, frozen_at) "
            "VALUES (?, ?, ?, ?, ?)",
            rows,
        )

    @staticmethod
    def count(
        tx: sqlite3.Connection, sim_id: str, turn: Optional[int] = None
    ) -> int:
        if turn is None:
            row = tx.execute(
                "SELECT COUNT(*) AS n FROM commands WHERE simulation_id = ?", (sim_id,)
            ).fetchone()
        else:
            row = tx.execute(
                "SELECT COUNT(*) AS n FROM commands WHERE simulation_id = ? AND turn = ?",
                (sim_id, turn),
            ).fetchone()
        return int(row["n"])


# ---------------------------------------------------------------- AgentCall
class AgentCallRepo:
    """五席调用记录（施工文档 §5.1 / §13.2 / §13.3）。

    §5.1：不新建「大臣调用表」，复用 agent_calls，靠 seat / wave 区分。
    §13.2：payload_json 仍为完整权威载荷；三个新列只是可索引的查询键。
    """

    @staticmethod
    def save_batch(tx: sqlite3.Connection, calls: Iterable[AgentCall]) -> None:
        """批量写入调用记录。

        输入：写事务连接与 AgentCall 序列（可为空）。
        输出：无。
        异常：主键冲突等 sqlite3.IntegrityError 向上抛出，由事务回滚。
        """
        rows = [
            (
                c.id,
                c.simulation_id,
                c.turn,
                c.country_id,
                c.status.value,
                c.model_dump_json(),
                _iso(c.created_at),
                # 旧单领袖记录 seat=None，写入 NULL，继续可读（§5.1）。
                c.seat.value if c.seat is not None else None,
                c.wave.value if c.wave is not None else None,
                c.court_session_id or None,
            )
            for c in calls
        ]
        if not rows:
            return
        tx.executemany(
            "INSERT INTO agent_calls "
            "(id, simulation_id, turn, country_id, status, payload_json, created_at, "
            "seat, wave, court_session_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )

    @staticmethod
    def count(tx: sqlite3.Connection, sim_id: str) -> int:
        row = tx.execute(
            "SELECT COUNT(*) AS n FROM agent_calls WHERE simulation_id = ?", (sim_id,)
        ).fetchone()
        return int(row["n"])

    @staticmethod
    def list_by_turn(
        tx: sqlite3.Connection,
        sim_id: str,
        turn: int,
        seat: Optional[CourtSeat] = None,
    ) -> list[AgentCall]:
        """按回合读取调用记录，可可选地只取某一席（施工文档 §13.3）。

        排序（§7.4）：country_id → COURT_SEAT_ORDER 席位序 → created_at → id。
        波次完成顺序可以不同，但读出来的顺序必须稳定，否则 §16.3 的
        「两次运行 canonical JSON 一致」无法成立。

        输入：连接、模拟 id、回合号、可选席位。
        输出：AgentCall 列表；无匹配时为空列表。
        异常：payload_json 损坏时 pydantic ValidationError 向上抛出，不静默跳过。
        """
        order = (
            f"ORDER BY country_id ASC, {_seat_rank_sql()} ASC, "
            "created_at ASC, id ASC"
        )
        if seat is None:
            rows = tx.execute(
                "SELECT payload_json FROM agent_calls "
                f"WHERE simulation_id = ? AND turn = ? {order}",
                (sim_id, turn),
            ).fetchall()
        else:
            rows = tx.execute(
                "SELECT payload_json FROM agent_calls "
                f"WHERE simulation_id = ? AND turn = ? AND seat = ? {order}",
                (sim_id, turn, seat.value),
            ).fetchall()
        return [AgentCall.model_validate_json(r["payload_json"]) for r in rows]


# ---------------------------------------------------------------- Idempotency
class IdempotencyRepo:
    """支撑 §3.3.1 `POST /turns/advance` 幂等语义（不属于业务表，为补充表）。"""

    @staticmethod
    def find(
        tx: sqlite3.Connection, sim_id: str, key: str
    ) -> Optional[tuple[int, str]]:
        row = tx.execute(
            "SELECT turn, response_json FROM idempotency_keys "
            "WHERE simulation_id = ? AND key = ?",
            (sim_id, key),
        ).fetchone()
        if not row:
            return None
        return int(row["turn"]), row["response_json"]

    @staticmethod
    def save(
        tx: sqlite3.Connection,
        sim_id: str,
        key: str,
        turn: int,
        response_json: str,
    ) -> None:
        tx.execute(
            "INSERT INTO idempotency_keys "
            "(simulation_id, key, turn, response_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (sim_id, key, turn, response_json, _iso(datetime.now(timezone.utc))),
        )


# ---------------------------------------------------------- ExecutedCommand
class ExecutedCommandRepo:
    """实际执行命令（阳奉阴违后）的持久化（施工文档 §13.2 / §13.3）。

    §2.3 不变量：官方诏令留在 commands 表，本表只存阶段 8 之后的实际执行命令，
    两者不互相覆写。

    [自行决断 D-04] payload_json 存整个 ExecutionContext（内含 effective_command），
    而不是只存 TurnCommandSet。理由：§13.2 明确 court_minutes 只是审计投影、
    不反向驱动结算，因此偏移痕迹必须在权威表里有家；ExecutionContext 是唯一
    同时持有实际命令、资源信封、外交语气与偏移列表的契约对象。
    官方命令 payload 的哈希不受本表影响（§16.2-6）。详见 docs/DECISIONS.md D-04。
    """

    @staticmethod
    def _row_id(sim_id: str, turn: int, country_id: str) -> str:
        """确定性主键（§16.3：ID 若影响种子即为缺陷，故不用随机 UUID）。"""
        return f"{sim_id}:{turn}:{country_id}"

    @staticmethod
    def save_batch(
        tx: sqlite3.Connection,
        sim_id: str,
        contexts: Iterable[ExecutionContext],
    ) -> None:
        """批量写入实际执行命令。

        输入：写事务连接、模拟 id、ExecutionContext 序列（可为空）。
        输出：无。
        异常：sqlite3.DatabaseError 向上抛出，由调用方事务回滚。

        同一 (sim, turn, country) 重复写入会覆盖：幂等重试（§16.2-7）写回
        完全相同的内容，不应因主键冲突而失败。
        """
        created_at = _iso(datetime.now(timezone.utc))
        rows = []
        for ctx in contexts:
            turn = ctx.effective_command.turn
            country_id = ctx.effective_command.country_id
            rows.append(
                (
                    ExecutedCommandRepo._row_id(sim_id, turn, country_id),
                    sim_id,
                    ctx.official_command_id,
                    turn,
                    country_id,
                    ctx.model_dump_json(),
                    created_at,
                )
            )
        if not rows:
            return
        tx.executemany(
            "INSERT OR REPLACE INTO executed_commands "
            "(id, simulation_id, official_command_id, turn, country_id, "
            "payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )

    @staticmethod
    def list_by_turn(
        tx: sqlite3.Connection, sim_id: str, turn: int
    ) -> list[ExecutionContext]:
        """按回合读取实际执行命令，按 country_id 升序稳定排序。

        输入：连接、模拟 id、回合号。
        输出：ExecutionContext 列表；无匹配时为空列表。
        异常：payload_json 损坏时 pydantic ValidationError 向上抛出。
        """
        rows = tx.execute(
            "SELECT payload_json FROM executed_commands "
            "WHERE simulation_id = ? AND turn = ? ORDER BY country_id ASC",
            (sim_id, turn),
        ).fetchall()
        return [ExecutionContext.model_validate_json(r["payload_json"]) for r in rows]

    @staticmethod
    def get_for_country(
        tx: sqlite3.Connection, sim_id: str, turn: int, country_id: str
    ) -> Optional[ExecutionContext]:
        """读取单国单回合的实际执行命令。

        输入：连接、模拟 id、回合号、国家 id。
        输出：ExecutionContext；不存在时为 None。
        异常：payload_json 损坏时 pydantic ValidationError 向上抛出。
        """
        row = tx.execute(
            "SELECT payload_json FROM executed_commands "
            "WHERE simulation_id = ? AND turn = ? AND country_id = ?",
            (sim_id, turn, country_id),
        ).fetchone()
        if not row:
            return None
        return ExecutionContext.model_validate_json(row["payload_json"])


# ---------------------------------------------------------------- CourtMinute
class CourtMinuteRepo:
    """朝议纪要的持久化（施工文档 §12 / §13.2 / §13.3）。

    §13.2：纪要是审计投影，不反向驱动结算。
    §13.2 UNIQUE(simulation_id, turn, country_id)：同回合同国只能有一份纪要。
    """

    @staticmethod
    def save_batch(tx: sqlite3.Connection, minutes: Iterable[CourtMinute]) -> None:
        """批量写入朝议纪要。

        输入：写事务连接、CourtMinute 序列（可为空）。
        输出：无。
        异常：sqlite3.DatabaseError 向上抛出，由调用方事务回滚。

        使用 INSERT OR REPLACE：幂等重试写回相同纪要不应报错，且 §16.2-7
        要求「不重复纪要」——UNIQUE 约束保证同回合同国始终只有一行。
        """
        rows = [
            (
                m.id,
                m.simulation_id,
                m.turn,
                m.country_id,
                m.session_id,
                m.model_dump_json(),
                _iso(m.created_at),
            )
            for m in minutes
        ]
        if not rows:
            return
        tx.executemany(
            "INSERT OR REPLACE INTO court_minutes "
            "(id, simulation_id, turn, country_id, session_id, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )

    @staticmethod
    def list_by_turn(
        tx: sqlite3.Connection, sim_id: str, turn: int
    ) -> list[CourtMinute]:
        """按回合读取全部国家的纪要，按 country_id 升序稳定排序。

        输入：连接、模拟 id、回合号。
        输出：CourtMinute 列表；无匹配时为空列表。
        异常：payload_json 损坏时 pydantic ValidationError 向上抛出。
        """
        rows = tx.execute(
            "SELECT payload_json FROM court_minutes "
            "WHERE simulation_id = ? AND turn = ? ORDER BY country_id ASC",
            (sim_id, turn),
        ).fetchall()
        return [CourtMinute.model_validate_json(r["payload_json"]) for r in rows]

    @staticmethod
    def list_for_country(
        tx: sqlite3.Connection, sim_id: str, country_id: str
    ) -> list[CourtMinute]:
        """读取一国的全部历史纪要，按回合升序。

        输入：连接、模拟 id、国家 id。
        输出：CourtMinute 列表；无匹配时为空列表。
        异常：payload_json 损坏时 pydantic ValidationError 向上抛出。
        """
        rows = tx.execute(
            "SELECT payload_json FROM court_minutes "
            "WHERE simulation_id = ? AND country_id = ? ORDER BY turn ASC",
            (sim_id, country_id),
        ).fetchall()
        return [CourtMinute.model_validate_json(r["payload_json"]) for r in rows]

    @staticmethod
    def get(
        tx: sqlite3.Connection, sim_id: str, turn: int, country_id: str
    ) -> Optional[CourtMinute]:
        """读取单国单回合的纪要。

        输入：连接、模拟 id、回合号、国家 id。
        输出：CourtMinute；不存在时为 None。
        异常：payload_json 损坏时 pydantic ValidationError 向上抛出。
        """
        row = tx.execute(
            "SELECT payload_json FROM court_minutes "
            "WHERE simulation_id = ? AND turn = ? AND country_id = ?",
            (sim_id, turn, country_id),
        ).fetchone()
        if not row:
            return None
        return CourtMinute.model_validate_json(row["payload_json"])


__all__ = [
    "SimulationRepo",
    "TurnRepo",
    "SnapshotRepo",
    "EventRepo",
    "CommandRepo",
    "AgentCallRepo",
    "ExecutedCommandRepo",
    "CourtMinuteRepo",
    "IdempotencyRepo",
]
