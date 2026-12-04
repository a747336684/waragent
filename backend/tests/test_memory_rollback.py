"""Defect-DD 回归：国家长期记忆的写回必须在写事务**提交之后**才发生。

背景（施工文档 §3.2.2 单事务契约 / §11.23 国家记忆）：
`TurnOrchestrator._advance_locked` 里，`record_turn_memories(...)` 曾写在
`with self._db.transaction() as tx:` 内部（紧接 AFTERMATH 之后、SNAPSHOT 之前）。
而 MemoryStore 是**进程内内存对象**，不参与 SQLite 事务：一旦写事务在
写快照 / 写 turns / 写幂等键阶段失败而回滚，数据库会干净地回到上一回合，
但记忆里已经留下了一批**从未真正发生过的回合**的幻象记忆，且会在下一回合
通过 `state_compiler.top_for_decision` 进入 LLM 提示词。

这与 Defect-Z 修复的 SSE “提交后才推送”属于同一类契约（参见 turn_orchestrator
里的注释“事务已提交后才推送：回滚的回合不得推送幻象事件”），但记忆写回当时漏改。
本文件锁定修复后的行为，并同时验证正常回合的记忆写回未被删除。
"""
from __future__ import annotations

import os
import tempfile

import pytest

from app.engine import turn_orchestrator as to_mod
from app.engine.errors import TurnTransactionError
from app.engine.turn_orchestrator import TurnOrchestrator
from app.persistence.database import Database
from app.persistence.repositories import SnapshotRepo as RealSnapshotRepo
from app.scenarios.loader import load_scenario

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios",
    "default_world.yaml",
)


def _bootstrap(max_turns=3, seed=42):
    tmp = tempfile.NamedTemporaryFile(
        prefix="waragent_mem_", suffix=".sqlite", delete=False
    )
    tmp.close()
    db = Database(tmp.name)
    orch = TurnOrchestrator(db)
    lr = load_scenario(SCENARIO_PATH)
    sim = orch.bootstrap(lr.scenario, random_seed=seed, max_turns=max_turns)
    return orch, db, sim


class _BoomSnapshotRepo:
    """只让 SNAPSHOT 写入失败的测试替身（非生产代码）。

    注意注入点选得比 Defect-Z 的 UPKEEP 失败更靠后：必须晚于
    `record_turn_memories` 的原位置，才能暴露“已写记忆但事务回滚”。
    """

    @staticmethod
    def save(tx, snap):
        raise RuntimeError("injected SNAPSHOT write failure")

    @staticmethod
    def load_latest(tx, sim_id):
        return RealSnapshotRepo.load_latest(tx, sim_id)

    @staticmethod
    def load(tx, sim_id, turn):
        return RealSnapshotRepo.load(tx, sim_id, turn)

    @staticmethod
    def count(tx, sim_id):
        return RealSnapshotRepo.count(tx, sim_id)


def _spy_on_memories():
    """返回 (calls, install, restore)：记录 record_turn_memories 的调用。"""
    calls: list[int] = []
    original = to_mod.record_turn_memories

    def spy(memory_store, events, valid_country_ids):
        calls.append(len(events))
        return original(memory_store, events, valid_country_ids)

    def install() -> None:
        to_mod.record_turn_memories = spy

    def restore() -> None:
        to_mod.record_turn_memories = original

    return calls, install, restore


def _total_entries(store) -> int:
    return sum(len(v) for v in store.entries.values())


# --------------------------------------------------------------- 核心回归
def test_memory_write_back_not_executed_when_turn_rolls_back():
    """Defect-DD 核心：回滚的回合不得写入任何记忆。"""
    orch, db, sim = _bootstrap()
    calls, install, restore = _spy_on_memories()
    real_repo = to_mod.SnapshotRepo
    try:
        install()
        to_mod.SnapshotRepo = _BoomSnapshotRepo
        try:
            with pytest.raises(TurnTransactionError):
                orch.advance(sim.id, expected_turn=0, idempotency_key="mem-boom")
        finally:
            to_mod.SnapshotRepo = real_repo
            restore()

        assert calls == [], (
            "Defect-DD：记忆写回在写事务内执行，事务回滚后仍留下了幻象记忆"
        )
    finally:
        db.close()


def test_rolled_back_turn_leaves_memory_store_untouched():
    """回滚后记忆库存量必须与回合开始前完全一致。"""
    orch, db, sim = _bootstrap()
    real_repo = to_mod.SnapshotRepo
    try:
        store = orch._get_memory_store(sim.id)
        # 预置一条哨兵记忆，确保测试不依赖“初始为空”这个弱前提。
        store.write_from_event(
            country_id="SENTINEL",
            event_type="war.declared",
            turn=0,
            source_event_id="sentinel-event",
            template_vars={"a": "X", "b": "Y", "casus_belli": "哨兵"},
        )
        before = _total_entries(store)
        assert before == 1

        to_mod.SnapshotRepo = _BoomSnapshotRepo
        try:
            with pytest.raises(TurnTransactionError):
                orch.advance(sim.id, expected_turn=0, idempotency_key="mem-boom-2")
        finally:
            to_mod.SnapshotRepo = real_repo

        assert _total_entries(store) == before, (
            "Defect-DD：回滚的回合向记忆库注入了额外条目"
        )
        # 哨兵未被污染
        assert [e.source_event_id for e in store.entries["SENTINEL"]] == [
            "sentinel-event"
        ]
    finally:
        db.close()


# ------------------------------------------------- 保护：正常路径功能未被删除
def test_successful_turn_still_records_memories():
    """修复不得删除功能：成功的回合仍须恰好调用一次记忆写回。"""
    orch, db, sim = _bootstrap()
    calls, install, restore = _spy_on_memories()
    try:
        install()
        try:
            orch.advance(sim.id, expected_turn=0, idempotency_key="mem-ok")
        finally:
            restore()
        assert len(calls) == 1, f"记忆写回调用次数异常：{calls}"
    finally:
        db.close()


def test_memory_write_back_sees_all_turn_events():
    """写回必须拿到本回合**全量**事件（而非被提前截断的子集）。"""
    orch, db, sim = _bootstrap()
    calls, install, restore = _spy_on_memories()
    try:
        install()
        try:
            result = orch.advance(sim.id, expected_turn=0, idempotency_key="mem-ok-2")
        finally:
            restore()
        assert calls, "记忆写回未被调用"
        assert calls[0] == result.events_count, (
            f"写回只看到 {calls[0]} 事件，但本回合共 {result.events_count} 个"
        )
    finally:
        db.close()


def test_memory_store_still_usable_after_a_rolled_back_turn():
    """回滚不得把记忆库搞成不可用状态：随后的正常回合仍能正常写回。"""
    orch, db, sim = _bootstrap()
    real_repo = to_mod.SnapshotRepo
    try:
        to_mod.SnapshotRepo = _BoomSnapshotRepo
        try:
            with pytest.raises(TurnTransactionError):
                orch.advance(sim.id, expected_turn=0, idempotency_key="mem-boom-3")
        finally:
            to_mod.SnapshotRepo = real_repo

        calls, install, restore = _spy_on_memories()
        install()
        try:
            # 回滚后 current_turn 仍为 0，因此 expected_turn 仍为 0。
            result = orch.advance(sim.id, expected_turn=0, idempotency_key="mem-after")
        finally:
            restore()
        assert result.turn == 1
        assert len(calls) == 1
    finally:
        db.close()
