"""A0 验收：内政欠账的兑现点（施工文档 A §12 Commit A0 / 冻结契约 §5.6）。

覆盖 DoD：
- 到期欠账扣 ``stability_cost`` 与 ``shortfall_manpower``，并发一条结构化事件。
- 兑现后容器清空；T+2 不再扣第二次（D-206 的函数级对应项）。
- 未到期欠账不动；未知 ``reason_code``（如后续朝廷层的 BROKEN_PROMISE）
  走同一条路径，不得被分支吞掉。
- 跳回合重放确定：同一输入产出同一事件序列与同一世界数值。

本文件只依赖 domain + engine.deferred_effects，不拉持久化与 API。
"""
from __future__ import annotations

from app.domain.court import CourtSeat
from app.domain.enums import EventDomain, TurnPhase
from app.domain.execution import DeferredDomesticEffect
from app.engine.deferred_effects import (
    DEFERRED_EFFECT_EVENT_TYPE,
    apply_deferred_domestic_effects,
)

from ._step8_helpers import bare_world, country, region


def _effect(
    cid="a",
    *,
    turn=2,
    stability_cost=0.02,
    shortfall=120,
    reason="INTERIOR_UNDERMOBILIZE",
    suffix="",
) -> DeferredDomesticEffect:
    return DeferredDomesticEffect(
        effect_id=f"dde:{cid}:t{turn - 1}:{reason}{suffix}",
        country_id=cid,
        apply_on_turn=turn,
        shortfall_manpower=shortfall,
        stability_cost=stability_cost,
        source_seat=CourtSeat.INTERIOR_MINISTER,
        reason_code=reason,
    )


def _world(*effects, stability=0.60, avail=1000):
    w = bare_world(
        [country("a", stability=stability, avail=avail)],
        [region("a_cap", "a")],
    )
    w.deferred_domestic_effects.extend(effects)
    return w


# ------------------------------------------------------------------ 兑现
def test_due_effect_deducts_stability_and_manpower():
    w = _world(_effect(turn=2, stability_cost=0.02, shortfall=120))
    world, events = apply_deferred_domestic_effects(w, 2)

    assert round(world.countries["a"].stability, 6) == 0.58
    assert world.countries["a"].manpower_available == 880
    assert len(events) == 1


def test_payout_emits_structured_upkeep_event():
    w = _world(_effect(turn=2))
    _, events = apply_deferred_domestic_effects(w, 2, seq_start=7)

    ev = events[0]
    assert ev.type == DEFERRED_EFFECT_EVENT_TYPE
    assert ev.phase is TurnPhase.UPKEEP
    assert ev.domain is EventDomain.DOMESTIC
    assert ev.turn == 2
    assert ev.sequence == 7
    assert ev.actor_country_ids == ["a"]
    assert ev.visibility.is_visible_to("a")
    assert not ev.visibility.is_visible_to("b")

    ni = ev.numeric_impact
    assert ni["reason_code"] == "INTERIOR_UNDERMOBILIZE"
    assert ni["source_seat"] == CourtSeat.INTERIOR_MINISTER.value
    assert ni["apply_on_turn"] == 2
    assert ni["stability_cost"] == 0.02
    assert round(ni["stability_before"] - ni["stability_after"], 6) == 0.02
    assert ni["manpower_available_before"] - ni["manpower_available_after"] == 120


# ------------------------------------------------------ 容器生命周期（DoD 主线）
def test_container_cleared_and_no_repeat_deduction_at_t_plus_2():
    """T 不动 → T+1 扣一次且容器清空 → T+2 不再扣。"""
    w = _world(_effect(turn=2, stability_cost=0.02, shortfall=120))

    # T（=1）：欠账已排队但未到期，世界不动。
    world, events_t = apply_deferred_domestic_effects(w, 1)
    assert events_t == []
    assert round(world.countries["a"].stability, 6) == 0.60
    assert world.countries["a"].manpower_available == 1000
    assert len(world.deferred_domestic_effects) == 1

    # T+1（=2）：兑现一次，容器清空。
    world, events_t1 = apply_deferred_domestic_effects(world, 2)
    assert len(events_t1) == 1
    assert round(world.countries["a"].stability, 6) == 0.58
    assert world.countries["a"].manpower_available == 880
    assert world.deferred_domestic_effects == []

    # T+2（=3）：无账可付，数值完全不变。
    world, events_t2 = apply_deferred_domestic_effects(world, 3)
    assert events_t2 == []
    assert round(world.countries["a"].stability, 6) == 0.58
    assert world.countries["a"].manpower_available == 880
    assert world.deferred_domestic_effects == []


def test_effect_for_later_turn_is_left_in_container():
    w = _world(_effect(turn=5))
    world, events = apply_deferred_domestic_effects(w, 2)
    assert events == []
    assert len(world.deferred_domestic_effects) == 1
    assert round(world.countries["a"].stability, 6) == 0.60


def test_empty_container_is_noop():
    w = _world()
    world, events = apply_deferred_domestic_effects(w, 2)
    assert events == []
    assert world.deferred_domestic_effects == []
    assert round(world.countries["a"].stability, 6) == 0.60


# ------------------------------------------------------ reason_code 一视同仁
def test_unknown_reason_code_is_paid_through_the_same_path():
    """朝廷层后续会往同一容器塞 BROKEN_PROMISE；不得被分支吞掉。"""
    w = _world(
        _effect(turn=2, reason="BROKEN_PROMISE", stability_cost=0.07, shortfall=0)
    )
    world, events = apply_deferred_domestic_effects(w, 2)

    assert len(events) == 1
    assert events[0].numeric_impact["reason_code"] == "BROKEN_PROMISE"
    assert round(world.countries["a"].stability, 6) == 0.53
    assert world.deferred_domestic_effects == []


def test_multiple_effects_same_turn_all_paid_and_ordered():
    w = _world(
        _effect(turn=2, reason="BROKEN_PROMISE", stability_cost=0.05, shortfall=0),
        _effect(turn=2, stability_cost=0.02, shortfall=10),
    )
    world, events = apply_deferred_domestic_effects(w, 2)

    # 确定性：按 (country_id, effect_id) 字典序，BROKEN_PROMISE < INTERIOR_...
    assert [e.numeric_impact["reason_code"] for e in events] == [
        "BROKEN_PROMISE",
        "INTERIOR_UNDERMOBILIZE",
    ]
    assert [e.sequence for e in events] == [0, 1]
    assert round(world.countries["a"].stability, 6) == 0.53
    assert world.countries["a"].manpower_available == 990
    assert world.deferred_domestic_effects == []


# ------------------------------------------------------------------ 饱和与健壮性
def test_stability_and_manpower_never_go_negative():
    w = _world(
        _effect(turn=2, stability_cost=0.90, shortfall=5000),
        stability=0.10,
        avail=100,
    )
    world, events = apply_deferred_domestic_effects(w, 2)
    assert world.countries["a"].stability == 0.0
    assert world.countries["a"].manpower_available == 0
    assert len(events) == 1


def test_effect_for_unknown_country_is_dequeued_without_event():
    w = _world(_effect(cid="ghost", turn=2))
    world, events = apply_deferred_domestic_effects(w, 2)
    assert events == []
    assert world.deferred_domestic_effects == []


def test_replay_is_deterministic():
    def run():
        w = _world(
            _effect(turn=2, suffix=":1"),
            _effect(turn=2, reason="BROKEN_PROMISE", stability_cost=0.07, shortfall=3),
        )
        world, events = apply_deferred_domestic_effects(w, 2, seq_start=4)
        return (
            [(e.sequence, e.type, e.numeric_impact) for e in events],
            world.countries["a"].stability,
            world.countries["a"].manpower_available,
        )

    assert run() == run()
