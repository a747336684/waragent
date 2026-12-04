"""B4 · 承诺、世仇与恩义历史账契约。"""
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.agents import court_state_compiler as compiler
from app.agents.court_state_compiler import compile_court_view, compile_state_facts
from app.agents.seat_prompt_renderer import render_seat_prompt
from app.agents.tokens import estimate_tokens
from app.domain.court import CourtSeat
from app.domain.court_memos import AdvisoryLimits, LimitSource
from app.domain.relations_ledger import (
    LedgerEntry, LedgerKind, RelationLedger, WARN_ENTRY_THRESHOLD,
    active_entries, append_ledger_entry, decay_relation_ledgers,
    derive_ledger_entry_id, is_archived, parse_ledger_rules, settle_due_promises,
)
from app.domain.ruleset import load_ruleset
from app.domain.visibility_court import register_court_layer_visibility
from app.engine import civ_court_hooks as hooks
from tests._court_baseline_fixture import build_world

ROOT = Path(__file__).resolve().parent / "fixtures" / "rulesets"
RID = "b4_ledger_fixture"


def _rules():
    return parse_ledger_rules(load_ruleset(ROOT / RID).ledger)


@dataclass
class Sim:
    id: str = "sim-b4"


@dataclass
class World:
    ruleset_id: str = RID
    turn_span_years: float = 2.0
    simulation: Sim = field(default_factory=Sim)
    relation_ledger: dict = field(default_factory=dict)
    deferred_domestic_effects: list = field(default_factory=list)
    countries: dict = field(default_factory=dict)
    regions: dict = field(default_factory=dict)
    wars: dict = field(default_factory=dict)
    proposals: dict = field(default_factory=dict)
    country_policy: dict = field(default_factory=dict)


def _limits():
    return AdvisoryLimits(
        finance_gold=1000, finance_manpower=1000, finance_food=1000,
        finance_source=LimitSource.MEMO, interior_manpower=1000,
        interior_source=LimitSource.MEMO, stability_cost=0.1,
        stability_cost_source=LimitSource.MEMO,
    )


def test_id_sequence_pair_and_promise_invariants() -> None:
    a = derive_ledger_entry_id("a|b", LedgerKind.GRUDGE, 3, "BETRAYAL", 0)
    assert a == derive_ledger_entry_id("a|b", "GRUDGE", 3, "BETRAYAL", 0)
    assert len(a) == 64
    assert a != derive_ledger_entry_id("a|b", "GRUDGE", 3, "BETRAYAL", 1)
    with pytest.raises(ValidationError):
        LedgerEntry(kind=LedgerKind.PROMISE)
    good = LedgerEntry(kind=LedgerKind.GRUDGE, turn=2, opened_turn=2,
        entry_id="x", pair_key="a|b", from_country_id="a", to_country_id="b")
    with pytest.raises(ValidationError):
        RelationLedger(pair_key="b|c", entries=[good])
    w = World()
    e1 = append_ledger_entry(w, kind=LedgerKind.GRUDGE, from_country_id="a",
        to_country_id="b", opened_turn=3, weight=.8, cause="BETRAYAL")
    e2 = append_ledger_entry(w, kind=LedgerKind.GRUDGE, from_country_id="a",
        to_country_id="b", opened_turn=3, weight=.7, cause="BETRAYAL")
    assert e1.entry_id != e2.entry_id


def test_decay_archive_warning_never_deletes() -> None:
    w, rules = World(), _rules()
    entries = [append_ledger_entry(w, kind=LedgerKind.GRUDGE,
        from_country_id="a", to_country_id="b", opened_turn=1,
        weight=x, cause="CONQUEST") for x in (1.0,.9,.8,.7,.1)]
    warnings = decay_relation_ledgers(w, 2, rules)
    assert entries[0].weight == pytest.approx(.8)
    assert len(w.relation_ledger["a|b"].entries) == 5
    assert is_archived(entries[-1], rules)
    assert entries[-1] not in active_entries(w, "a", rules)
    assert any(x.startswith(WARN_ENTRY_THRESHOLD + ":a|b:5:4") for x in warnings)


def test_breach_adds_reverse_grudge_and_only_one_next_turn_effect() -> None:
    w, rules = World(countries={"a":{"acceptance":.4}, "b":{"acceptance":.6}}), _rules()
    promise = append_ledger_entry(w, kind=LedgerKind.PROMISE,
        from_country_id="a", to_country_id="b", opened_turn=1, due_turn=2,
        weight=1, summary="援助承诺")
    before = repr(w.countries)
    out = settle_due_promises(w, 3, rules)
    assert len(out) == 1 and out[0].broken and repr(w.countries) == before
    grudges = [e for e in w.relation_ledger["a|b"].entries if e.kind is LedgerKind.GRUDGE]
    assert len(grudges) == 1
    assert (grudges[0].from_country_id, grudges[0].to_country_id) == ("b","a")
    effect = w.deferred_domestic_effects[0]
    assert effect.apply_on_turn == 4 and effect.country_id == "a"
    assert effect.stability_cost == pytest.approx(.07)
    assert effect.reason_code == "BROKEN_PROMISE"
    assert effect.source_seat is CourtSeat.FOREIGN_MINISTER
    settle_due_promises(w, 3, rules)
    assert len(w.deferred_domestic_effects) == 1
    assert promise.settled_turn == 3


def _views(monkeypatch):
    world = build_world(sim_id="sim-b4-view")
    # B5 的事实编译器还会读取科技、词典、计分与民食等已正式接线的文明事实，
    # 因而这里必须给它一个可完整加载的产品规则包。历史账本身仍由下一行精确
    # monkeypatch 到 B4 夹具；不要把测试夹具复制进产品 rulesets 目录。
    world.ruleset_id = "classical"
    register_court_layer_visibility()
    monkeypatch.setattr(compiler, "relation_ledger_rules", lambda _: _rules())
    cid = sorted(world.countries)[0]
    other = sorted(x for x in world.countries if x != cid)[0]
    for i,(kind,weight) in enumerate(((LedgerKind.GRUDGE,.9),(LedgerKind.PROMISE,.8),
            (LedgerKind.GRATITUDE,.7),(LedgerKind.GRUDGE,.6),(LedgerKind.GRUDGE,.1))):
        append_ledger_entry(world, kind=kind, from_country_id=cid,
            to_country_id=other, opened_turn=1,
            due_turn=9 if kind is LedgerKind.PROMISE else None,
            weight=weight, cause="ZZTEST_CAUSE", summary=f"ZZTEST_{i}")
    facts = compile_state_facts(country_id=cid, world=world)
    result = {}
    for seat in CourtSeat:
        result[seat] = compile_court_view(seat=seat, facts=facts, world=world,
            court_state=world.courts[cid], advisory_limits=_limits()
            if seat in {CourtSeat.WAR_MINISTER,CourtSeat.FOREIGN_MINISTER,CourtSeat.MONARCH}
            else None)
    return result


def test_seat_clipping_and_prompt_sentinel_leakage(monkeypatch) -> None:
    views = _views(monkeypatch)
    finance = views[CourtSeat.FINANCE_MINISTER].visible_facts
    assert not hasattr(finance,"ledger_entries") and not hasattr(finance,"has_old_grudge")
    assert views[CourtSeat.WAR_MINISTER].visible_facts.has_old_grudge is True
    assert views[CourtSeat.INTERIOR_MINISTER].visible_facts.has_unfulfilled_promise is True
    foreign = views[CourtSeat.FOREIGN_MINISTER].visible_facts
    assert [e.weight for e in foreign.ledger_entries] == [.9,.8,.7]
    assert foreign.ledger_remaining_count == 1
    monarch = views[CourtSeat.MONARCH].visible_facts
    assert len(monarch.ledger_summaries) == 1
    prompts = {seat: render_seat_prompt(views[seat])[1] for seat in (
        CourtSeat.WAR_MINISTER,CourtSeat.FINANCE_MINISTER,
        CourtSeat.FOREIGN_MINISTER,CourtSeat.INTERIOR_MINISTER)}
    assert "ZZTEST" not in prompts[CourtSeat.FINANCE_MINISTER]
    assert "ZZTEST" not in prompts[CourtSeat.WAR_MINISTER]
    assert "ZZTEST" not in prompts[CourtSeat.INTERIOR_MINISTER]
    assert "ZZTEST_0" in prompts[CourtSeat.FOREIGN_MINISTER]
    assert "ZZTEST_3" not in prompts[CourtSeat.FOREIGN_MINISTER]
    assert "另有 1 条" in prompts[CourtSeat.FOREIGN_MINISTER]
    assert estimate_tokens(prompts[CourtSeat.FOREIGN_MINISTER]) <= 6000


def test_aftermath_hook_records_breach_note(monkeypatch) -> None:
    w, rules = World(), _rules()
    append_ledger_entry(w, kind=LedgerKind.PROMISE, from_country_id="a",
        to_country_id="b", opened_turn=1, due_turn=2, weight=1)
    monkeypatch.setattr(hooks, "ledger_rules", lambda _: rules)
    monkeypatch.setattr(hooks, "policy_rules", lambda _: None)
    hooks.reset_court_upkeep_log()
    hooks.run_court_aftermath_hook(w, 3)
    assert len(w.deferred_domestic_effects) == 1
    assert len(hooks.ledger_change_notes("sim-b4", 3, "a")) == 1
