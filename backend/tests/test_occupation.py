"""Step 8 Package G：occupation 引擎单测（施工文档 §11.17）。"""
from __future__ import annotations

from app.domain.enums import EventDomain
from app.engine.occupation import apply_occupation
from tests._step8_helpers import bare_world, country, make_war, region


def test_occupation_turns_increments_only_for_hostile_control():
    a, b = country("a"), country("b")
    r_own = region("b1", "b", controller="b", occ_turns=0)
    r_occ = region("b2", "b", controller="a", occ_turns=2)
    w = bare_world([a, b], [r_own, r_occ], wars={"war1": make_war()})
    apply_occupation(w, 5)
    assert w.regions["b1"].occupation_turns == 0
    assert w.regions["b2"].occupation_turns == 3


def test_occupation_cost_deducts_and_flags_underfunded():
    a = country("a", treasury=200)
    b = country("b")
    r = region("b1", "b", controller="a", pop=1000)   # cost = 4
    w = bare_world([a, b], [r], wars={"war1": make_war()})
    _, events, _ = apply_occupation(w, 5)
    cost_e = [e for e in events if e.type == "war.occupation_cost" and "a" in e.actor_country_ids][0]
    assert cost_e.numeric_impact["cost"] == 4
    assert w.countries["a"].treasury == 196
    assert cost_e.numeric_impact["garrison_underfunded"] is False


def test_underfunded_triggers_resistance_and_stability_penalty():
    a = country("a", treasury=1, stability=0.60)
    b = country("b")
    r = region("b1", "b", controller="a", pop=100000)   # cost = 400 > 1
    w = bare_world([a, b], [r], wars={"war1": make_war()})
    _, events, resist = apply_occupation(w, 5)
    assert "b1" in resist
    assert w.countries["a"].treasury == 0
    assert any(e.type == "war.resistance" for e in events)
    # 本地区仅 -0.02，不达封顶
    assert abs(w.countries["a"].stability - 0.58) < 1e-9


def test_periodic_unrest_every_5_turns():
    a = country("a", treasury=1_000_000)   # 足额，仅靠周期触发
    b = country("b")
    r = region("b1", "b", controller="a", pop=100, occ_turns=4)   # 本回合 +1 = 5
    w = bare_world([a, b], [r], wars={"war1": make_war()})
    _, events, resist = apply_occupation(w, 6)
    assert "b1" in resist
    assert w.regions["b1"].occupation_turns == 5


def test_stability_penalty_capped_per_turn():
    a = country("a", treasury=0, stability=0.90)   # 全部 underfunded → 逐地区 -0.02
    b = country("b")
    regs = [region(f"b{i}", "b", controller="a", pop=1000) for i in range(1, 11)]
    w = bare_world([a, b], regs, wars={"war1": make_war()})
    apply_occupation(w, 5)
    # 10 * 0.02 = 0.20，但封顶 0.10
    assert abs(w.countries["a"].stability - 0.80) < 1e-9


def test_resistance_does_not_change_ownership_or_control():
    a = country("a", treasury=0)
    b = country("b")
    r = region("b1", "b", controller="a", pop=10000)
    w = bare_world([a, b], [r], wars={"war1": make_war()})
    apply_occupation(w, 5)
    assert w.regions["b1"].owner_country_id == "b"
    assert w.regions["b1"].controller_country_id == "a"


def test_resistance_generates_no_casualties():
    a = country("a", treasury=0)
    b = country("b")
    r = region("b1", "b", controller="a", pop=10000)
    w = bare_world([a, b], [r], wars={"war1": make_war()})
    before = (w.countries["a"].manpower_mobilized,
              w.countries["b"].manpower_mobilized)
    apply_occupation(w, 5)
    after = (w.countries["a"].manpower_mobilized,
             w.countries["b"].manpower_mobilized)
    assert before == after


def test_no_occupation_no_events():
    a, b = country("a"), country("b")
    r = region("a1", "a", controller="a")
    w = bare_world([a, b], [r])
    _, events, resist = apply_occupation(w, 5)
    assert events == []
    assert resist == set()
