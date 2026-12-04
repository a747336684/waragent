"""三波调度器的并发与屏障测试（施工文档 §3.3 / §7.4 / §15 Commit 4 DoD）。

DoD 原文要求：带时间戳的 stub 证明同波两席重叠、第二波最早开始不早于
第一波最晚结束。本文件就是那份证明。

重叠性不靠时间戳巧合去推，而是用 ``threading.Barrier`` 硬碰：若调度器退化成
串行，屏障会超时碰碎，计数对不上。
"""
from __future__ import annotations

import logging
import threading
import time

from app.domain.court import CourtSeat, CourtWave
from app.engine.court_decision_service import (
    LIMIT_WAVE_SEATS,
    REQUEST_WAVE_SEATS,
    RULING_WAVE_SEATS,
    WAVE_SEATS,
    CourtWaveScheduler,
    SeatTiming,
    WaveTiming,
)

# 崩溃隔离用例会故意抛异常，调度器会把栈打到日志里。测试输出不需要那堆噪声。
logging.getLogger("waragent.court").setLevel(logging.CRITICAL)

COUNTRIES = ("C_A", "C_B")


def _tasks(seats: tuple[CourtSeat, ...]) -> list[tuple[str, CourtSeat]]:
    return [(c, s) for c in COUNTRIES for s in seats]


def test_wave_seat_tables_match_three_wave_layout() -> None:
    assert LIMIT_WAVE_SEATS == (CourtSeat.FINANCE_MINISTER, CourtSeat.INTERIOR_MINISTER)
    assert REQUEST_WAVE_SEATS == (CourtSeat.WAR_MINISTER, CourtSeat.FOREIGN_MINISTER)
    assert RULING_WAVE_SEATS == (CourtSeat.MONARCH,)
    assert WAVE_SEATS[CourtWave.LIMITS] == LIMIT_WAVE_SEATS
    assert WAVE_SEATS[CourtWave.REQUESTS] == REQUEST_WAVE_SEATS
    assert WAVE_SEATS[CourtWave.RULING] == RULING_WAVE_SEATS
    # 三波加起来恰好五席，不多不少。
    total = sum(len(v) for v in WAVE_SEATS.values())
    assert total == 5


def test_scheduler_rejects_non_positive_workers() -> None:
    try:
        CourtWaveScheduler(max_workers=0)
    except ValueError as exc:
        assert "max_workers" in str(exc)
    else:
        raise AssertionError("max_workers=0 必须被拒绝")


def test_same_wave_seats_actually_overlap() -> None:
    """DoD 第一条：同波两席真并行。"""
    tasks = _tasks(LIMIT_WAVE_SEATS)
    barrier = threading.Barrier(len(tasks))
    passed: list[str] = []
    lock = threading.Lock()

    def runner(country_id: str, seat: CourtSeat) -> None:
        # 串行执行时这里会超时抛 BrokenBarrierError，passed 就凑不齐。
        barrier.wait(5.0)
        time.sleep(0.02)
        with lock:
            passed.append(f"{country_id}:{seat.value}")

    sched = CourtWaveScheduler(max_workers=8)
    timing = sched.run_wave(wave=CourtWave.LIMITS, tasks=tasks, runner=runner)

    assert len(passed) == len(tasks)
    assert len(timing.seat_timings) == len(tasks)
    assert timing.max_overlap() >= 2
    assert timing.wave is CourtWave.LIMITS


def test_second_wave_starts_after_first_wave_finishes() -> None:
    """DoD 第二条：波次之间是硬屏障。"""
    sched = CourtWaveScheduler(max_workers=8)

    def slow(country_id: str, seat: CourtSeat) -> None:
        time.sleep(0.02)

    t1 = sched.run_wave(wave=CourtWave.LIMITS, tasks=_tasks(LIMIT_WAVE_SEATS), runner=slow)
    t2 = sched.run_wave(
        wave=CourtWave.REQUESTS, tasks=_tasks(REQUEST_WAVE_SEATS), runner=slow
    )

    assert t1.latest_finish is not None
    assert t2.earliest_start is not None
    assert t2.earliest_start >= t1.latest_finish
    # 屏障不能把同波内部的并行也给杀掉。
    assert t1.max_overlap() >= 2
    assert t2.max_overlap() >= 2


def test_duplicate_seat_task_rejected() -> None:
    sched = CourtWaveScheduler()
    dup = [
        ("C_A", CourtSeat.FINANCE_MINISTER),
        ("C_A", CourtSeat.FINANCE_MINISTER),
    ]
    try:
        sched.run_wave(wave=CourtWave.LIMITS, tasks=dup, runner=lambda c, s: None)
    except ValueError as exc:
        assert "\u91cd\u590d\u5e2d\u4f4d\u4efb\u52a1" in str(exc)
    else:
        raise AssertionError("\u540c\u4e00\u6ce2\u91cd\u590d\u5e2d\u4f4d\u5fc5\u987b\u88ab\u62d2\u7edd")


def test_one_seat_crash_does_not_cancel_siblings() -> None:
    """§7.4：某席失败只影响本席。"""
    tasks = _tasks(LIMIT_WAVE_SEATS)
    done: list[tuple[str, str]] = []
    lock = threading.Lock()

    def runner(country_id: str, seat: CourtSeat) -> None:
        if country_id == "C_A" and seat is CourtSeat.FINANCE_MINISTER:
            raise RuntimeError("boom")
        with lock:
            done.append((country_id, seat.value))

    sched = CourtWaveScheduler(max_workers=4)
    timing = sched.run_wave(wave=CourtWave.LIMITS, tasks=tasks, runner=runner)

    assert len(done) == len(tasks) - 1
    # 炸掉的那席也必须留下时间戳，否则重叠度统计会失真。
    assert len(timing.seat_timings) == len(tasks)


def test_empty_wave_is_legal() -> None:
    sched = CourtWaveScheduler()
    empty = sched.run_wave(wave=CourtWave.RULING, tasks=[], runner=lambda c, s: None)
    assert empty.seat_timings == ()
    assert empty.earliest_start is None
    assert empty.latest_finish is None
    assert empty.max_overlap() == 0


def test_single_task_wave_runs_serially() -> None:
    sched = CourtWaveScheduler()
    seen: list[str] = []
    timing = sched.run_wave(
        wave=CourtWave.RULING,
        tasks=[("C_A", CourtSeat.MONARCH)],
        runner=lambda c, s: seen.append(c),
    )
    assert seen == ["C_A"]
    assert timing.max_overlap() == 1


def test_seat_timings_are_stably_sorted() -> None:
    sched = CourtWaveScheduler(max_workers=8)
    timing = sched.run_wave(
        wave=CourtWave.LIMITS,
        tasks=_tasks(LIMIT_WAVE_SEATS),
        runner=lambda c, s: None,
    )
    keys = [(t.country_id, t.seat.value) for t in timing.seat_timings]
    assert keys == sorted(keys)


def test_max_overlap_treats_touching_intervals_as_disjoint() -> None:
    touching = WaveTiming(
        wave=CourtWave.LIMITS,
        started_at=0.0,
        finished_at=2.0,
        seat_timings=(
            SeatTiming(
                country_id="C_A",
                seat=CourtSeat.FINANCE_MINISTER,
                started_at=0.0,
                finished_at=1.0,
            ),
            SeatTiming(
                country_id="C_A",
                seat=CourtSeat.INTERIOR_MINISTER,
                started_at=1.0,
                finished_at=2.0,
            ),
        ),
    )
    assert touching.max_overlap() == 1

    overlapping = WaveTiming(
        wave=CourtWave.LIMITS,
        started_at=0.0,
        finished_at=2.0,
        seat_timings=(
            SeatTiming(
                country_id="C_A",
                seat=CourtSeat.FINANCE_MINISTER,
                started_at=0.0,
                finished_at=1.5,
            ),
            SeatTiming(
                country_id="C_A",
                seat=CourtSeat.INTERIOR_MINISTER,
                started_at=0.5,
                finished_at=2.0,
            ),
        ),
    )
    assert overlapping.max_overlap() == 2
    assert overlapping.earliest_start == 0.0
    assert overlapping.latest_finish == 2.0


def test_seat_timing_duration() -> None:
    t = SeatTiming(
        country_id="C_A",
        seat=CourtSeat.MONARCH,
        started_at=1.25,
        finished_at=3.75,
    )
    assert abs(t.duration - 2.5) < 1e-9
