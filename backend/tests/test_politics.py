"""Step 8 Package G：politics 引擎单测（施工文档 §11.16 / §11.18）。"""
from __future__ import annotations

from app.domain.enums import (
    BattleOutcome, EventDomain, GovernmentStatus, TurnPhase, WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.engine.politics import apply_politics
from tests._step8_helpers import bare_world, country, make_war, region


def _battle_event(cid_att, cid_def, war_id, *, att_loss=0, def_loss=0,
                  outcome=BattleOutcome.STALEMATE, sim_id="sim_step8", turn=5):
    return DomainEvent(
        simulation_id=sim_id, turn=turn, sequence=0,
        phase=TurnPhase.COMBAT, domain=EventDomain.WAR,
        type="war.battle_resolved",
        actor_country_ids=[cid_att], subject_ids=[war_id],
        description="", numeric_impact={
            "war_id": war_id, "outcome": outcome.value,
            "attacker_losses_by_country": {cid_att: att_loss},
            "defender_losses_by_country": {cid_def: def_loss},
        },
        visibility=EventVisibility.public(),
    )


def _control_change_event(from_cid, to_cid, region_id, sim_id="sim_step8", turn=5):
    return DomainEvent(
        simulation_id=sim_id, turn=turn, sequence=0,
        phase=TurnPhase.COMBAT, domain=EventDomain.WAR,
        type="war.region_control_changed",
        actor_country_ids=[to_cid], subject_ids=[region_id],
        description="", numeric_impact={
            "from_country": from_cid, "to_country": to_cid, "region_id": region_id,
        },
        visibility=EventVisibility.public(),
    )


def test_exhaustion_grows_with_losses_and_lost_regions():
    a, b = country("a"), country("b")
    w = bare_world([a, b], [region("a1", "a"), region("b1", "b")],
                   wars={"war1": make_war()})
    cur = [
        _battle_event("b", "a", "war1", att_loss=500, def_loss=2000),
        _control_change_event("a", "b", "a1"),
    ]
    apply_politics(w, 5, cur_events=cur)
    # v1.23 收尾（修复项 4）：伤亡项改为「占常备军比例」。
    # 旧口径：2000 伤亡 x exhaustion_per_1k_losses(0.01) = +0.02，
    # 与国家体量无关，且小得被自然衰减抹平。
    # 新口径：常备军 = mobilized(1000) + 本回合伤亡(2000) = 3000，
    #   casualty_ratio = 2000/3000 = 2/3，伤亡项 = 1.20 x 2/3 = 0.80。
    #   一回合打没两倍于常备军的人，本就应该是举国动摇的灾难。
    # 再加丢一地区(+0.03) 与 ACTIVE 战争每回合(+0.03) = 0.86。
    expected = 1.20 * (2000 / 3000) + 0.03 + 0.03
    assert abs(w.countries["a"].war_exhaustion - expected) < 1e-9


def test_exhaustion_decays_without_combat():
    a = country("a", exhaustion=0.30)
    b = country("b")
    w = bare_world([a, b], [region("a1", "a")], wars={"war1": make_war()})
    apply_politics(w, 5, cur_events=[])   # 未参战 → -0.02
    # v1.20 第二步：宣而不战也要消耗国力——战争回合 +0.03 减未参战衰减
    # -0.02，净 +0.01。这正是本次要修的「长期对峙疲劳恒为 0」。
    assert abs(w.countries["a"].war_exhaustion - 0.31) < 1e-9


def test_government_status_strained_and_crisis_thresholds():
    # STRAINED：稳定度低于 strained_stability
    a = country("a", stability=0.40, exhaustion=0.0)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    apply_politics(w, 5, cur_events=[])
    assert w.countries["a"].government_status is GovernmentStatus.STRAINED
    # CRISIS：疲劳高于 crisis_exhaustion
    b = country("b", exhaustion=0.85)
    w2 = bare_world([country("a"), b], [region("b1", "b")],
                    wars={"war1": make_war()})
    apply_politics(w2, 5, cur_events=[])
    assert w2.countries["b"].government_status is GovernmentStatus.CRISIS


def test_strike_triggers_above_exhaustion_threshold_once_per_war():
    a = country("a", exhaustion=0.83)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    _, events1 = apply_politics(w, 5, cur_events=[])
    strikes = [e for e in events1 if e.type == "domestic.strike"]
    assert len(strikes) == 1
    # 下一回合传入 prior_events 不重复触发
    _, events2 = apply_politics(w, 6, cur_events=[], prior_events=events1)
    strikes2 = [e for e in events2 if e.type == "domestic.strike"]
    assert strikes2 == []


def test_mutiny_returns_manpower_and_lowers_front_morale():
    a = country("a", exhaustion=0.88, stability=0.35, mob=1000, avail=0)
    b = country("b")
    w = bare_world([a, b], [region("a1", "a")], wars={"war1": make_war()})
    from app.domain.models import Front
    w.fronts["f1"] = Front(
        id="f1", war_id="war1", side_a_countries=["a"], side_b_countries=["b"],
        border_regions_a=["a1"], border_regions_b=["b1"],
        morale_by_country={"a": 0.60}, readiness_by_country={"a": 0.60},
        supply_by_country={"a": 1.0}, entrenchment_by_country={"a": 0.0},
    )
    apply_politics(w, 5, cur_events=[])
    assert w.countries["a"].manpower_mobilized == 950
    assert w.countries["a"].manpower_available == 50
    assert abs(w.fronts["f1"].morale_by_country["a"] - 0.50) < 1e-9


def test_government_crisis_forces_negotiation_pressure_floor():
    a = country("a", exhaustion=0.93, stability=0.25)
    b = country("b")
    w = bare_world([a, b], [region("a1", "a")], wars={"war1": make_war()})
    _, events = apply_politics(w, 5, cur_events=[])
    assert any(e.type == "domestic.government_crisis" for e in events)
    ws = [e for e in events if e.type == "war.score_updated" and e.numeric_impact["country_id"] == "a"]
    assert ws and ws[0].numeric_impact["negotiation_pressure"] >= 0.85


def test_war_score_reflects_territory_battles_casualties():
    a, b = country("a"), country("b")
    r_taken = region("b1", "b", controller="a")
    w = bare_world([a, b], [region("a1", "a"), r_taken], wars={"war1": make_war()})
    cur = [
        _battle_event("a", "b", "war1", att_loss=100, def_loss=1000,
                      outcome=BattleOutcome.DECISIVE_ATTACKER_WIN),
    ]
    _, events = apply_politics(w, 5, cur_events=cur)
    ws = {(e.numeric_impact["country_id"]): e for e in events if e.type == "war.score_updated"}
    assert ws["a"].numeric_impact["war_score"] > 0.5
    assert ws["b"].numeric_impact["war_score"] < 0.5


def test_negotiation_pressure_clamped_to_unit_range():
    a = country("a", exhaustion=0.50, stability=0.50)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    _, events = apply_politics(w, 5, cur_events=[])
    for e in events:
        if e.type != "war.score_updated":
            continue
        assert 0.0 <= e.numeric_impact["negotiation_pressure"] <= 1.0
        assert 0.0 <= e.numeric_impact["war_score"] <= 1.0


def test_ended_wars_get_no_score_events():
    a, b = country("a"), country("b")
    war = make_war()
    war.status = WarStatus.ENDED
    w = bare_world([a, b], [region("a1", "a")], wars={"war1": war})
    _, events = apply_politics(w, 5, cur_events=[])
    assert not any(e.type == "war.score_updated" for e in events)


def _crisis_event(cid, *, turn=4, war_id="war1", sim_id="sim_step8"):
    """Previously emitted domestic.government_crisis for cid."""
    return DomainEvent(
        simulation_id=sim_id, turn=turn, sequence=0,
        phase=TurnPhase.AFTERMATH, domain=EventDomain.DOMESTIC,
        type="domestic.government_crisis",
        actor_country_ids=[cid], subject_ids=[cid, war_id],
        description="", numeric_impact={"war_id": war_id,
                                        "negotiation_pressure_floor": 0.85},
        visibility=EventVisibility.public(),
    )


def _pressure_for(events, cid):
    rows = [e for e in events
            if e.type == "war.score_updated"
            and e.numeric_impact["country_id"] == cid]
    assert rows
    return rows[0].numeric_impact["negotiation_pressure"]


def test_crisis_pressure_floor_persists_after_trigger_turn():
    """11.18: the 0.85 floor applies whenever the crisis has ever fired."""
    a = country("a", exhaustion=0.20, stability=0.90)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    _, events = apply_politics(w, 6, cur_events=[],
                               prior_events=[_crisis_event("a", turn=4)])
    # the crisis is not re-triggered (11.16 dedupe) but the floor still holds
    assert not any(e.type == "domestic.government_crisis" for e in events)
    assert _pressure_for(events, "a") >= 0.85


def test_crisis_pressure_floor_only_for_the_affected_country():
    a = country("a", exhaustion=0.20, stability=0.90)
    b = country("b", exhaustion=0.20, stability=0.90)
    w = bare_world([a, b], [region("a1", "a")], wars={"war1": make_war()})
    _, events = apply_politics(w, 6, cur_events=[],
                               prior_events=[_crisis_event("a", turn=4)])
    assert _pressure_for(events, "a") >= 0.85
    assert _pressure_for(events, "b") < 0.85


def test_without_prior_crisis_pressure_stays_below_floor():
    a = country("a", exhaustion=0.20, stability=0.90)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    _, events = apply_politics(w, 6, cur_events=[], prior_events=[])
    assert _pressure_for(events, "a") < 0.85


def _engine_control_change_event(old_ctrl, new_ctrl, region_id,
                                 sim_id="sim_step8", turn=5, war_id="war1"):
    """COMBAT 引擎实际写入的载荷口径（old_controller / new_controller）。"""
    return DomainEvent(
        simulation_id=sim_id, turn=turn, sequence=0,
        phase=TurnPhase.COMBAT, domain=EventDomain.WAR,
        type="war.region_control_changed",
        actor_country_ids=[new_ctrl], subject_ids=[region_id],
        description="", numeric_impact={
            "region_id": region_id, "old_controller": old_ctrl,
            "new_controller": new_ctrl, "war_id": war_id,
        },
        visibility=EventVisibility.public(),
    )


def test_lost_region_exhaustion_reads_engine_field_names():
    """11.16：丢失地区的疲劳增量对 COMBAT 引擎真实事件生效。"""
    a, b = country("a"), country("b")
    w = bare_world([a, b], [region("a1", "a", controller="b"), region("b1", "b")],
                   wars={"war1": make_war()})
    cur = [
        _battle_event("b", "a", "war1", att_loss=0, def_loss=0),
        _engine_control_change_event("a", "b", "a1"),
    ]
    apply_politics(w, 5, cur_events=cur)
    # a 参战（无伤亡）+ 丢一地区 → +0.03，不适用未参战衰减
    # v1.20 第二步：另计「处于 ACTIVE 战争每回合 +0.03」= 0.06。
    assert abs(w.countries["a"].war_exhaustion - 0.06) < 1e-9


def test_lost_region_exhaustion_not_credited_to_the_taker():
    a, b = country("a"), country("b")
    w = bare_world([a, b], [region("a1", "a", controller="b"), region("b1", "b")],
                   wars={"war1": make_war()})
    cur = [
        _battle_event("b", "a", "war1", att_loss=0, def_loss=0),
        _engine_control_change_event("a", "b", "a1"),
    ]
    apply_politics(w, 5, cur_events=cur)
    # 用例意图：失地疲劳只记在丢地方 a 头上，不能记给夺地方 b。
    # v1.20 第二步后 b 仍在战争中，故只应有战争回合项 +0.03，不含失地项。
    assert abs(w.countries["b"].war_exhaustion - 0.03) < 1e-9
    assert w.countries["b"].war_exhaustion < w.countries["a"].war_exhaustion


def test_lost_region_exhaustion_event_reports_lost_region_count():
    a, b = country("a"), country("b")
    w = bare_world([a, b], [region("a1", "a", controller="b"),
                            region("a2", "a", controller="b"), region("b1", "b")],
                   wars={"war1": make_war()})
    cur = [
        _battle_event("b", "a", "war1", att_loss=0, def_loss=0),
        _engine_control_change_event("a", "b", "a1"),
        _engine_control_change_event("a", "b", "a2"),
    ]
    _, events = apply_politics(w, 5, cur_events=cur)
    ex = [e for e in events
          if e.type == "domestic.exhaustion_updated" and "a" in e.actor_country_ids]
    assert ex and ex[0].numeric_impact["lost_regions"] == 2
    # v1.20 第二步：2 × 0.03 失地 + 0.03 战争回合 = 0.09。
    assert abs(w.countries["a"].war_exhaustion - 0.09) < 1e-9


def test_legacy_from_country_payload_still_counted():
    """向后兼容：旧口径 from_country/to_country 仍然计入。"""
    a, b = country("a"), country("b")
    w = bare_world([a, b], [region("a1", "a"), region("b1", "b")],
                   wars={"war1": make_war()})
    cur = [
        _battle_event("b", "a", "war1", att_loss=0, def_loss=0),
        _control_change_event("a", "b", "a1"),
    ]
    apply_politics(w, 5, cur_events=cur)
    # v1.20 第二步：失地 +0.03 与战争回合 +0.03，共 0.06。
    assert abs(w.countries["a"].war_exhaustion - 0.06) < 1e-9


def test_crisis_flag_set_on_country_when_crisis_fires():
    """11.18: government_crisis_ever_triggered flag set when crisis event emitted."""
    a = country("a", exhaustion=0.93, stability=0.25)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    assert not w.countries["a"].government_crisis_ever_triggered
    _, events = apply_politics(w, 5, cur_events=[])
    assert any(e.type == "domestic.government_crisis" for e in events)
    assert w.countries["a"].government_crisis_ever_triggered is True


def test_crisis_flag_not_set_when_no_crisis():
    a = country("a", exhaustion=0.20, stability=0.90)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    apply_politics(w, 5, cur_events=[])
    assert not w.countries["a"].government_crisis_ever_triggered


def test_crisis_flag_persists_across_turns_after_recovery():
    """Once set True, the flag stays True even when exhaustion/stability recover."""
    a = country("a", exhaustion=0.93, stability=0.25)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    apply_politics(w, 5, cur_events=[])  # crisis fires
    assert w.countries["a"].government_crisis_ever_triggered
    # Simulate recovery: stability/exhaustion back to safe zone
    w.countries["a"].stability = 0.80
    w.countries["a"].war_exhaustion = 0.10
    # second call must not reset flag
    apply_politics(w, 6, cur_events=[], prior_events=[
        _crisis_event("a", turn=5)
    ])
    assert w.countries["a"].government_crisis_ever_triggered


# ---------------------------------------- Defect N regression: dead code removal
from app.engine.politics import _war_battle_tally
from app.domain.enums import BattleOutcome
from types import SimpleNamespace

def _ns_event(war_id, attacker, defender, outcome, att_cas=10, def_cas=10):
    """Lightweight fake event accepted by _war_battle_tally.
    Keys must match what the function actually reads:
    attacker_losses_by_country / defender_losses_by_country.
    """
    return SimpleNamespace(
        type="war.battle_resolved",
        numeric_impact={
            "war_id": war_id,
            "attacker_id": attacker,
            "defender_id": defender,
            "outcome": outcome.value,
            # These two dicts determine is_attacker / is_defender lookup
            "attacker_losses_by_country": {attacker: att_cas},
            "defender_losses_by_country": {defender: def_cas},
        },
    )

def test_battle_tally_attacker_win_increments_win():
    """Defect-N regression: removing dead expression must not break win counting."""
    ev = _ns_event("war1", "a", "b", BattleOutcome.DECISIVE_ATTACKER_WIN)
    win, loss, own_cas, enemy_cas = _war_battle_tally([], [ev], "war1", "a")
    assert win == 1 and loss == 0, f"Expected win=1 loss=0, got win={win} loss={loss}"

def test_battle_tally_attacker_loss_increments_loss():
    """Defect-N regression: attack disaster => attacker loss goes up."""
    ev = _ns_event("war1", "a", "b", BattleOutcome.ATTACK_DISASTER)
    win, loss, own_cas, enemy_cas = _war_battle_tally([], [ev], "war1", "a")
    assert win == 0 and loss == 1, f"Expected win=0 loss=1, got win={win} loss={loss}"

def test_crisis_pressure_floor_persists_with_empty_prior_events():
    """Defect-T regression: floor must hold even when prior_events is empty
    (simulating turn N+2 where crisis fired at N, persisted via field)."""
    a = country("a", exhaustion=0.20, stability=0.90)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    # Simulate that crisis fired in a previous turn: set the flag directly
    w.countries["a"].government_crisis_ever_triggered = True
    _, events = apply_politics(w, 8, cur_events=[], prior_events=[])
    # Floor must be 0.85 even with no events in prior_events
    assert _pressure_for(events, "a") >= 0.85, (
        "Defect-T: crisis pressure floor lost when prior_events is empty"
    )


def test_crisis_does_not_retrigger_via_flag():
    """Defect-T regression: crisis must not fire again when flag is set,
    even if _already_triggered would return False (prior_events empty)."""
    a = country("a", exhaustion=0.93, stability=0.25)
    w = bare_world([a, country("b")], [region("a1", "a")],
                   wars={"war1": make_war()})
    w.countries["a"].government_crisis_ever_triggered = True
    _, events = apply_politics(w, 8, cur_events=[], prior_events=[])
    assert not any(e.type == "domestic.government_crisis" for e in events), (
        "Defect-T: crisis re-fired despite government_crisis_ever_triggered=True"
    )
