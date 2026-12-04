"""三波朝议编排的测试（施工文档 §7.1 / §7.3 / §7.4 / §5.4）。

无网关路径是主战场：一次网络请求不发，仍要每国落满五条逻辑席位记录，
四臣称病、君主降级为 HOLD，且一国失败不得拖垮其他国家。
"""
from __future__ import annotations

import logging
import os
import threading

from app.agents.memories import MemoryStore
from app.agents.errors import LlmTimeout
from app.agents.llm_gateway import LlmConfig, LlmGateway
from app.domain.court import COURT_SEAT_ORDER, MINISTER_SEATS, CourtSeat, CourtWave, SeatOutcome
from app.domain.court_memos import LimitSource
from app.domain.enums import AgentCallStatus, MilitaryAction, SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.court_decision_service import (
    LOGICAL_SEAT_RECORDS_PER_COUNTRY,
    NETWORK_CALLS_MAX_PER_COUNTRY,
    NETWORK_CALLS_MIN_PER_COUNTRY,
    CourtSession,
    compile_court_session,
    decide_courts_for_all_countries,
    estimate_court_call_budget,
    render_seat_prompt_stub,
    run_request_wave,
    session_id_for,
)
from app.scenarios.loader import load_scenario

logging.getLogger("waragent.court").setLevel(logging.CRITICAL)

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios",
    "default_world.yaml",
)


def _bootstrap_world(sim_id: str = "sim-court") -> WorldState:
    lr = load_scenario(SCENARIO_PATH)
    sim = Simulation(
        id=sim_id,
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=0,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


# ------------------------------------------------------------------ 会话底座


def test_session_id_is_deterministic_and_prefixed() -> None:
    """§2.7：确定性不得依赖内置 hash。同输入必同输出。"""
    w = _bootstrap_world()
    a1 = session_id_for(world=w, turn=3, country_id="asteria")
    a2 = session_id_for(world=w, turn=3, country_id="asteria")
    b = session_id_for(world=w, turn=3, country_id="borealis")
    t4 = session_id_for(world=w, turn=4, country_id="asteria")
    assert a1 == a2
    assert a1 != b
    assert a1 != t4
    assert a1.startswith("cs_")
    assert len(a1) == len("cs_") + 16


def test_compile_court_session_validates_inputs() -> None:
    w = _bootstrap_world()
    try:
        compile_court_session(world=w, country_id="asteria", turn=0)
    except ValueError as exc:
        assert "turn" in str(exc)
    else:
        raise AssertionError("turn=0 \u5fc5\u987b\u88ab\u62d2\u7edd")

    try:
        compile_court_session(world=w, country_id="no_such_country", turn=1)
    except ValueError as exc:
        assert "no_such_country" in str(exc)
    else:
        raise AssertionError("\u672a\u77e5\u56fd\u5bb6\u5fc5\u987b\u88ab\u62d2\u7edd")


def test_compile_court_session_is_pure() -> None:
    """编译阶段只结事实，不跑席位、不产命令。"""
    w = _bootstrap_world()
    s = compile_court_session(world=w, country_id="asteria", turn=2)
    assert isinstance(s, CourtSession)
    assert s.country_id == "asteria"
    assert s.turn == 2
    assert s.facts.country_id == "asteria"
    assert s.seat_results == {}
    assert s.limits is None
    assert s.command is None
    assert s.ruling is None


def test_session_to_result_refuses_incomplete_session() -> None:
    w = _bootstrap_world()
    s = compile_court_session(world=w, country_id="asteria", turn=1)
    try:
        s.to_result()
    except ValueError as exc:
        assert "\u7f3a\u5c11\u5e2d\u4f4d\u7ed3\u679c" in str(exc)
    else:
        raise AssertionError("\u4e0d\u5b8c\u6574\u4f1a\u8bdd\u4e0d\u5f97\u51bb\u7ed3")


# ------------------------------------------------------------------ 无网关路径


def test_no_gateway_run_yields_five_logical_records_per_country() -> None:
    """§7.3：gateway=None 时 0 次网络调用，但仍持久化五条逻辑席位结果。"""
    w = _bootstrap_world()
    results = decide_courts_for_all_countries(
        world=w, turn=1, memory_store=MemoryStore(), gateway=None
    )
    assert len(results) == len(w.countries)

    for r in results:
        assert len(r.agent_calls) == LOGICAL_SEAT_RECORDS_PER_COUNTRY
        assert set(r.seat_results.keys()) == set(COURT_SEAT_ORDER)
        # 四臣称病，君主降级。失败不造假：一份奏报也不得凭空出现。
        for seat in MINISTER_SEATS:
            sr = r.seat_results[seat]
            assert sr.outcome is SeatOutcome.SICK
            assert sr.memo is None
            call = next(c for c in r.agent_calls if c.seat is seat)
            assert call.validation_code == "NO_GATEWAY_CONFIGURED"
            assert not any("NO_MEMO_BLOCK" in e for e in call.parse_errors)
        monarch = r.seat_results[CourtSeat.MONARCH]
        assert monarch.outcome is SeatOutcome.DEGRADED
        # 每条记录都带齐了朝廷标签。
        for call in r.agent_calls:
            assert call.court_session_id == r.session_id
            assert call.seat is not None
            assert call.wave is not None
            assert call.status is AgentCallStatus.DEGRADED
            assert call.country_id == r.country_id
            assert call.turn == 1
        # 君主降级为 HOLD（§5.4）。
        assert r.command is not None
        assert r.command.degraded is True
        assert [m.action for m in r.command.military] == [MilitaryAction.HOLD]
        # 归一器属 Commit 5，本步 ruling 恒为 None。
        assert r.ruling is None


def test_minister_transport_timeout_keeps_transport_root_cause() -> None:
    """空响应的传输失败不能在诊断中伪装成格式错误。"""
    def timeout_transport(*_args, **_kwargs):
        raise LlmTimeout("simulated timeout")

    gateway = LlmGateway(
        LlmConfig(base_url="http://unused.invalid/v1", api_key="test", model="test-model"),
        transport=timeout_transport,
    )
    world = _bootstrap_world()
    results = decide_courts_for_all_countries(
        world=world,
        turn=1,
        memory_store=MemoryStore(),
        gateway=gateway,
    )
    for result in results:
        for call in result.agent_calls:
            if call.seat not in MINISTER_SEATS:
                continue
            assert call.seat_outcome is SeatOutcome.SICK
            assert call.validation_code == "MINISTER_TRANSPORT"
            assert any(e.startswith("MINISTER_TRANSPORT: LlmTimeout") for e in call.parse_errors)
            assert not any("NO_MEMO_BLOCK" in e for e in call.parse_errors)


def test_minister_transport_retries_follow_gateway_total() -> None:
    """四席应使用设置页的总传输重试数，而非单独固定为 0。"""
    attempts = {"count": 0}
    lock = threading.Lock()

    def timeout_transport(*_args, **_kwargs):
        with lock:
            attempts["count"] += 1
        raise LlmTimeout("simulated timeout")

    retries = 2
    gateway = LlmGateway(
        LlmConfig(
            base_url="http://unused.invalid/v1",
            api_key="test",
            model="test-model",
            transport_retries=retries,
        ),
        transport=timeout_transport,
    )
    world = _bootstrap_world()
    decide_courts_for_all_countries(
        world=world,
        turn=1,
        memory_store=MemoryStore(),
        gateway=gateway,
    )

    # 每国四席大臣和一位君主均应执行「初次 + 总重试数」次传输尝试。
    expected = len(world.countries) * (len(MINISTER_SEATS) + 1) * (1 + retries)
    assert attempts["count"] == expected


def test_seat_wave_tags_match_the_three_wave_layout() -> None:
    w = _bootstrap_world()
    results = decide_courts_for_all_countries(
        world=w, turn=1, memory_store=MemoryStore(), gateway=None
    )
    by_seat = {c.seat: c.wave for c in results[0].agent_calls}
    assert by_seat[CourtSeat.FINANCE_MINISTER] is CourtWave.LIMITS
    assert by_seat[CourtSeat.INTERIOR_MINISTER] is CourtWave.LIMITS
    assert by_seat[CourtSeat.WAR_MINISTER] is CourtWave.REQUESTS
    assert by_seat[CourtSeat.FOREIGN_MINISTER] is CourtWave.REQUESTS
    assert by_seat[CourtSeat.MONARCH] is CourtWave.RULING


def test_sick_ministers_degrade_limits_to_real_stock() -> None:
    """§5.4：财政称病退化为真实存量；内政称病不伪造 0 稳定代价。"""
    w = _bootstrap_world()
    results = decide_courts_for_all_countries(
        world=w, turn=1, memory_store=MemoryStore(), gateway=None
    )
    r = results[0]
    country = w.countries[r.country_id]
    limits = r.limits
    assert limits.finance_source is LimitSource.DEGRADED_STOCK
    assert limits.finance_gold == country.treasury
    assert limits.finance_manpower == country.manpower_available
    assert limits.finance_food == country.food_stock
    assert limits.interior_source is LimitSource.DEGRADED_STOCK
    assert limits.interior_manpower == country.manpower_available
    # 未知就是未知，不得写成 0.0。
    assert limits.stability_cost is None
    assert limits.stability_cost_source is LimitSource.UNKNOWN


# ------------------------------------------------------------------ 屏障与隔离


def test_wave_barrier_holds_end_to_end() -> None:
    """§3.3：端到端跑一次，三波依次不重叠，同波内部并行。"""
    w = _bootstrap_world()
    timings: list = []
    decide_courts_for_all_countries(
        world=w,
        turn=1,
        memory_store=MemoryStore(),
        gateway=None,
        timings_out=timings,
    )
    assert len(timings) == 3
    t1, t2, t3 = timings
    assert t1.wave is CourtWave.LIMITS
    assert t2.wave is CourtWave.REQUESTS
    assert t3.wave is CourtWave.RULING
    n = len(w.countries)
    assert len(t1.seat_timings) == 2 * n
    assert len(t2.seat_timings) == 2 * n
    assert len(t3.seat_timings) == n
    assert t2.earliest_start >= t1.latest_finish
    assert t3.earliest_start >= t2.latest_finish


def test_request_wave_refuses_to_start_without_limits() -> None:
    """屏障被破坏时宁可报错，不得静默让第二波读到空线。"""
    w = _bootstrap_world()
    sessions = [compile_court_session(world=w, country_id="asteria", turn=1)]
    try:
        run_request_wave(sessions=sessions, world=w, gateway=None)
    except ValueError as exc:
        assert "\u54a8\u8be2\u7ebf" in str(exc)
    else:
        raise AssertionError("\u7f3a\u54a8\u8be2\u7ebf\u65f6\u7b2c\u4e8c\u6ce2\u4e0d\u5f97\u5f00\u8dd1")


def test_duplicate_country_sessions_rejected() -> None:
    w = _bootstrap_world()
    s = compile_court_session(world=w, country_id="asteria", turn=1)
    try:
        run_request_wave(sessions=[s, s], world=w, gateway=None)
    except ValueError as exc:
        assert "\u91cd\u590d\u56fd\u5bb6" in str(exc)
    else:
        raise AssertionError("\u91cd\u590d\u56fd\u5bb6\u5fc5\u987b\u88ab\u62d2\u7edd")


def test_one_country_seat_failure_does_not_cancel_other_countries() -> None:
    """§7.4：某国席位全炸，其他国家照常出结果。"""
    w = _bootstrap_world()

    def exploding_renderer(view):
        if view.country_id == "asteria":
            raise RuntimeError("renderer boom")
        return render_seat_prompt_stub(view)

    results = decide_courts_for_all_countries(
        world=w,
        turn=1,
        memory_store=MemoryStore(),
        gateway=None,
        prompt_renderer=exploding_renderer,
    )
    assert len(results) == len(w.countries)
    by_country = {r.country_id: r for r in results}
    broken = by_country["asteria"]
    for seat in MINISTER_SEATS:
        sr = broken.seat_results[seat]
        assert sr.outcome is SeatOutcome.SICK
        assert sr.reason.startswith("SEAT_ORCHESTRATION_ERROR")
    # 君主不走席位渲染器，仍然产出降级命令。
    assert broken.command is not None
    assert len(broken.agent_calls) == LOGICAL_SEAT_RECORDS_PER_COUNTRY
    for cid, r in by_country.items():
        assert len(r.agent_calls) == LOGICAL_SEAT_RECORDS_PER_COUNTRY


def test_results_and_agent_calls_are_stably_sorted() -> None:
    """§7.4：按 country_id + CourtSeat 稳定排序后入库。"""
    w = _bootstrap_world()
    results = decide_courts_for_all_countries(
        world=w, turn=1, memory_store=MemoryStore(), gateway=None
    )
    ids = [r.country_id for r in results]
    assert ids == sorted(ids)
    order = list(COURT_SEAT_ORDER)
    for r in results:
        seats = [c.seat for c in r.agent_calls]
        assert seats == order


def test_eliminated_countries_are_skipped() -> None:
    w = _bootstrap_world()
    w.countries["asteria"].eliminated = True
    results = decide_courts_for_all_countries(
        world=w, turn=1, memory_store=MemoryStore(), gateway=None
    )
    assert "asteria" not in {r.country_id for r in results}
    assert len(results) == len(w.countries) - 1


def test_turn_must_be_positive() -> None:
    w = _bootstrap_world()
    try:
        decide_courts_for_all_countries(
            world=w, turn=0, memory_store=MemoryStore(), gateway=None
        )
    except ValueError as exc:
        assert "turn" in str(exc)
    else:
        raise AssertionError("turn=0 \u5fc5\u987b\u88ab\u62d2\u7edd")


# ------------------------------------------------------------------ 调用预算


def test_budget_separates_logical_records_from_network_calls() -> None:
    with_gw = estimate_court_call_budget(
        active_country_count=8, remaining_turns=5, gateway_configured=True
    )
    assert with_gw["logical_seat_records_per_turn"] == 8 * LOGICAL_SEAT_RECORDS_PER_COUNTRY
    assert with_gw["network_calls_min_per_turn"] == 8 * NETWORK_CALLS_MIN_PER_COUNTRY
    assert with_gw["network_calls_max_per_turn"] == 8 * NETWORK_CALLS_MAX_PER_COUNTRY
    assert with_gw["network_calls_min_total"] == 8 * NETWORK_CALLS_MIN_PER_COUNTRY * 5
    assert with_gw["logical_seat_records_total"] == 8 * 5 * 5
    assert with_gw["estimated_prompt_tokens"] > 0

    no_gw = estimate_court_call_budget(
        active_country_count=8, remaining_turns=5, gateway_configured=False
    )
    # 无网关：网络请求归零，逻辑席位记录不变。
    assert no_gw["network_calls_min_total"] == 0
    assert no_gw["network_calls_max_total"] == 0
    assert no_gw["estimated_prompt_tokens"] == 0
    assert no_gw["logical_seat_records_per_turn"] == with_gw["logical_seat_records_per_turn"]
    assert no_gw["logical_seat_records_total"] == with_gw["logical_seat_records_total"]


def test_budget_rejects_negative_inputs() -> None:
    for kwargs in (
        {"active_country_count": -1, "remaining_turns": 1, "gateway_configured": True},
        {"active_country_count": 1, "remaining_turns": -1, "gateway_configured": True},
    ):
        try:
            estimate_court_call_budget(**kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError(f"\u8d1f\u6570\u5165\u53c2\u5fc5\u987b\u88ab\u62d2\u7edd: {kwargs}")


# ------------------------------------------------------------------ 提示词 STUB


def test_prompt_stub_is_declared_and_carries_no_persona_text() -> None:
    """占位实现不得冒充成品：标题自报 STUB，不内联人格与训诫正文。"""
    w = _bootstrap_world()
    s = compile_court_session(world=w, country_id="asteria", turn=1)
    from app.agents.court_state_compiler import compile_court_view

    view = compile_court_view(seat=CourtSeat.FINANCE_MINISTER, facts=s.facts, world=w)
    system, user = render_seat_prompt_stub(view)
    assert system == ""
    assert "STUB PROMPT" in user
    assert CourtSeat.FINANCE_MINISTER.value in user
