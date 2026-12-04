"""Step 6：外交引擎单元测试（施工文档 §5 步骤 6 / §9.1）。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from app.domain.commands import DiplomaticCommand, MilitaryCommand, TurnCommandSet
from app.domain.constants import (
    EconomyConstants, MilitaryConstants, PeaceConstants, PoliticsConstants,
)
from app.domain.enums import (
    DiplomaticAction, EventDomain, GovernmentStatus, MilitaryAction,
    ProposalStatus, Terrain, TreatyType, WarGoalType, WarStatus,
)
from app.domain.models import Country, Persona, Proposal, Region, Simulation
from app.domain.world import WorldState
from app.engine.diplomacy import (
    CALL_TO_ARMS_TTL, DEFAULT_PROPOSAL_TTL, apply_diplomacy,
)


# ---------------------------------------------------------------- 公用 fixture
def _persona() -> Persona:
    return Persona(risk_tolerance=0.5, diplomatic_style="balanced",
                   aggression=0.5, honor_commitments=0.5)


def _country(cid: str, name: str, rep: float = 0.60) -> Country:
    return Country(
        id=cid, name=name, color="#123456",
        treasury=1000, food_stock=500,
        industry=0.5, stability=0.6, war_exhaustion=0.0,
        diplomatic_reputation=rep,
        manpower_available=1000, manpower_mobilized=0,
        military_quality=0.5, logistics_capacity=1.0,
        capital_region_id=f"{cid}_cap",
        government_status=GovernmentStatus.STABLE,
        persona=_persona(),
        readiness=0.5, morale=0.6,
    )


def _region(rid: str, owner: str) -> Region:
    return Region(
        id=rid, name=rid, owner_country_id=owner, controller_country_id=owner,
        population=100, food_output=20, industrial_output=20,
        terrain=Terrain.PLAINS, fortification_level=0, infrastructure=0.5,
        neighbors=[], geometry=[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]],
    )


def _consts() -> tuple[EconomyConstants, MilitaryConstants, PoliticsConstants, PeaceConstants]:
    ec = EconomyConstants(
        occupied_yield=0.35, tax_industry_weight=0.4, tax_stability_weight=0.3,
        tax_exhaustion_penalty=0.3, food_per_pop=0.01, food_per_troop=0.05,
        upkeep_per_troop=0.02, upkeep_front_multiplier=1.5, trade_bonus_rate=0.05,
        trade_bonus_max_treaties=3,
    )
    mc = MilitaryConstants(
        mobilize_ratio_default=0.10, mobilize_ratio_min=0.05, mobilize_ratio_max=0.30,
        mobilize_cost_per_troop=0.05, mobilize_stability_cost=0.03,
        logistics_troop_unit=5000, move_cost_per_troop=0.01, fortify_cost_base=200,
        raid_supply_factor=0.85, raid_supply_factor_with_recon=0.75,
    )
    pc = PoliticsConstants(
        exhaustion_per_1k_losses=0.010, exhaustion_per_lost_region=0.030,
        exhaustion_decay_no_combat=0.020, strained_stability=0.50,
        crisis_stability=0.30, strained_exhaustion=0.60, crisis_exhaustion=0.80,
        occupation_cost_per_pop=0.004, occupation_unrest_interval=5,
    )
    peace = PeaceConstants(
        reparations_max_ratio=0.5, overreach_extra_regions=1,
        overreach_reputation_penalty=0.05, overreach_reputation_penalty_max=0.15,
        regime_pressure_stability_cost=0.15,
        break_treaty_reputation_penalty=0.08,
        call_to_arms_reject_reputation_penalty=0.05,
    )
    return ec, mc, pc, peace


def _world(*countries: Country) -> WorldState:
    sim = Simulation(id="sim1", scenario_id="test", random_seed=42)
    ec, mc, pc, peace = _consts()
    regions = {f"{c.id}_cap": _region(f"{c.id}_cap", c.id) for c in countries}
    return WorldState(
        simulation=sim,
        countries={c.id: c for c in countries},
        regions=regions,
        wars={}, fronts={}, proposals={}, agreements={}, intel_estimates=[],
        economy_constants=ec, military_constants=mc,
        politics_constants=pc, peace_constants=peace,
    )


def _cmdset(cid: str, turn: int, *dips: DiplomaticCommand) -> TurnCommandSet:
    return TurnCommandSet(
        turn=turn, country_id=cid,
        military=MilitaryCommand(action=MilitaryAction.HOLD),
        diplomatic=list(dips),
        source_agent_call_id="test",
    )


# ============================================================== 测试
def test_none_action_produces_no_events():
    w = _world(_country("a", "A"), _country("b", "B"))
    cmd = _cmdset("a", 1, DiplomaticCommand(action=DiplomaticAction.NONE))
    _, events = apply_diplomacy(w, 1, {"a": cmd})
    assert events == []


def test_public_message_writes_public_event():
    w = _world(_country("a", "A"), _country("b", "B"))
    cmd = _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.SEND_PUBLIC_MESSAGE, target_country_id="b",
        payload={"text": "和平与发展"},
    ))
    _, events = apply_diplomacy(w, 1, {"a": cmd})
    assert len(events) == 1
    ev = events[0]
    assert ev.type == "diplomacy.public_message"
    assert ev.domain is EventDomain.DIPLOMACY
    assert ev.visibility.mode == "public"


def test_secret_message_restricted_visibility():
    w = _world(_country("a", "A"), _country("b", "B"), _country("c", "C"))
    cmd = _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.SEND_SECRET_MESSAGE, target_country_id="b",
        payload={"text": "密信"},
    ))
    _, events = apply_diplomacy(w, 1, {"a": cmd})
    assert len(events) == 1
    ev = events[0]
    assert ev.visibility.mode == "restricted"
    assert set(ev.visibility.country_ids) == {"a", "b"}
    assert ev.visibility.is_visible_to("c") is False


def test_propose_alliance_creates_pending_proposal():
    w = _world(_country("a", "A"), _country("b", "B"))
    cmd = _cmdset("a", 3, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_ALLIANCE, target_country_id="b",
    ))
    _, events = apply_diplomacy(w, 3, {"a": cmd})
    assert len(events) == 1
    assert events[0].type == "diplomacy.proposal_created"
    assert len(w.proposals) == 1
    prop = next(iter(w.proposals.values()))
    assert prop.type == "PROPOSE_ALLIANCE"
    assert prop.status is ProposalStatus.PENDING
    assert prop.expires_turn == 3 + DEFAULT_PROPOSAL_TTL
    assert prop.recipients == ["b"]


def test_accept_alliance_produces_treaty():
    w = _world(_country("a", "A"), _country("b", "B"))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_ALLIANCE, target_country_id="b",
    ))})
    pid = next(iter(w.proposals.keys()))
    _, events = apply_diplomacy(w, 2, {"b": _cmdset("b", 2, DiplomaticCommand(
        action=DiplomaticAction.ACCEPT_PROPOSAL, payload={"proposal_id": pid},
    ))})
    types = [e.type for e in events]
    assert "diplomacy.proposal_accepted" in types
    assert "diplomacy.treaty_signed" in types
    assert w.proposals[pid].status is ProposalStatus.ACCEPTED
    assert len(w.agreements) == 1
    ag = next(iter(w.agreements.values()))
    assert ag.type is TreatyType.ALLIANCE
    assert set(ag.parties) == {"a", "b"}
    assert ag.active is True
    assert ag.end_turn is None  # 联盟无固定期限


def test_accept_trade_has_end_turn():
    w = _world(_country("a", "A"), _country("b", "B"))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_TRADE, target_country_id="b",
    ))})
    pid = next(iter(w.proposals.keys()))
    apply_diplomacy(w, 2, {"b": _cmdset("b", 2, DiplomaticCommand(
        action=DiplomaticAction.ACCEPT_PROPOSAL, payload={"proposal_id": pid},
    ))})
    ag = next(iter(w.agreements.values()))
    assert ag.type is TreatyType.TRADE
    assert ag.end_turn == 2 + 10


def test_non_aggression_text_duration_does_not_override_fixed_ten_turn_rule():
    w = _world(_country("a", "A"), _country("b", "B"))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_NON_AGGRESSION,
        target_country_id="b",
        payload={"content": "互不先动兵戈一回合"},
    ))})
    pid = next(iter(w.proposals.keys()))
    apply_diplomacy(w, 2, {"b": _cmdset("b", 2, DiplomaticCommand(
        action=DiplomaticAction.ACCEPT_PROPOSAL,
        payload={"proposal_id": pid},
    ))})
    agreement = next(iter(w.agreements.values()))
    assert agreement.type is TreatyType.NON_AGGRESSION
    assert agreement.end_turn == 12


def test_reject_proposal_marks_rejected_no_reputation_change():
    w = _world(_country("a", "A"), _country("b", "B", rep=0.60))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_NON_AGGRESSION, target_country_id="b",
    ))})
    pid = next(iter(w.proposals.keys()))
    _, events = apply_diplomacy(w, 2, {"b": _cmdset("b", 2, DiplomaticCommand(
        action=DiplomaticAction.REJECT_PROPOSAL, payload={"proposal_id": pid},
    ))})
    assert any(e.type == "diplomacy.proposal_rejected" for e in events)
    assert w.proposals[pid].status is ProposalStatus.REJECTED
    # 普通提议拒绝不扣信誉（仅 CALL_TO_ARMS 拒绝才扣）
    assert w.countries["b"].diplomatic_reputation == pytest.approx(0.60)


def test_call_to_arms_rejection_reduces_reputation():
    w = _world(_country("a", "A"), _country("b", "B", rep=0.60))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.CALL_TO_ARMS, target_country_id="b",
        payload={"war_id": "war_x"},
    ))})
    pid = next(iter(w.proposals.keys()))
    assert w.proposals[pid].expires_turn == 1 + CALL_TO_ARMS_TTL
    _, events = apply_diplomacy(w, 2, {"b": _cmdset("b", 2, DiplomaticCommand(
        action=DiplomaticAction.REJECT_PROPOSAL, payload={"proposal_id": pid},
    ))})
    assert any(e.type == "diplomacy.call_to_arms_rejected" for e in events)
    penalty = w.peace_constants.call_to_arms_reject_reputation_penalty
    assert w.countries["b"].diplomatic_reputation == pytest.approx(0.60 - penalty)


def test_call_to_arms_expiry_penalizes_recipient():
    w = _world(_country("a", "A"), _country("b", "B", rep=0.60))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.CALL_TO_ARMS, target_country_id="b",
        payload={"war_id": "war_x"},
    ))})
    pid = next(iter(w.proposals.keys()))
    # v1.37：TTL 变为 2（抵消一回合投递延迟），本用例不再写死回合号：
    # T=1 创建，expires_turn = 1 + CALL_TO_ARMS_TTL；进入下一回合开头时过期。
    _, events = apply_diplomacy(w, 1 + CALL_TO_ARMS_TTL + 1, {})
    assert w.proposals[pid].status is ProposalStatus.EXPIRED
    assert any(e.type == "diplomacy.call_to_arms_unanswered" for e in events)
    penalty = w.peace_constants.call_to_arms_reject_reputation_penalty
    assert w.countries["b"].diplomatic_reputation == pytest.approx(0.60 - penalty)


def test_regular_proposal_expiry_no_reputation_change():
    w = _world(_country("a", "A"), _country("b", "B", rep=0.60))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_TRADE, target_country_id="b",
    ))})
    pid = next(iter(w.proposals.keys()))
    # v1.37：T=1 创建，expires_turn = 1 + DEFAULT_PROPOSAL_TTL；下一回合开头过期。
    _, events = apply_diplomacy(w, 1 + DEFAULT_PROPOSAL_TTL + 1, {})
    assert w.proposals[pid].status is ProposalStatus.EXPIRED
    assert any(e.type == "diplomacy.proposal_expired" for e in events)
    assert w.countries["b"].diplomatic_reputation == pytest.approx(0.60)


def test_accept_after_terminal_state_is_noop():
    w = _world(_country("a", "A"), _country("b", "B"))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_ALLIANCE, target_country_id="b",
    ))})
    pid = next(iter(w.proposals.keys()))
    # 先拒绝
    apply_diplomacy(w, 2, {"b": _cmdset("b", 2, DiplomaticCommand(
        action=DiplomaticAction.REJECT_PROPOSAL, payload={"proposal_id": pid},
    ))})
    # 再接受：需静默丢弃（不改状态、不持久化双重条约）
    _, events2 = apply_diplomacy(w, 3, {"b": _cmdset("b", 3, DiplomaticCommand(
        action=DiplomaticAction.ACCEPT_PROPOSAL, payload={"proposal_id": pid},
    ))})
    assert events2 == []
    assert w.proposals[pid].status is ProposalStatus.REJECTED
    assert len(w.agreements) == 0


def test_declare_war_produces_war_and_event():
    w = _world(_country("a", "A"), _country("b", "B"))
    cmd = _cmdset("a", 5, DiplomaticCommand(
        action=DiplomaticAction.DECLARE_WAR, target_country_id="b",
        payload={
            "casus_belli": "恶意侵犯",
            "war_goals": [{"type": "TAKE_REGION",
                           "target_country_id": "b",
                           "target_region_id": "b_cap"}],
        },
    ))
    _, events = apply_diplomacy(w, 5, {"a": cmd})
    assert len(events) == 1
    ev = events[0]
    assert ev.type == "war.declared"
    assert ev.domain is EventDomain.WAR
    assert len(w.wars) == 1
    war = next(iter(w.wars.values()))
    assert war.attackers == ["a"] and war.defenders == ["b"]
    assert war.status is WarStatus.ACTIVE
    assert len(war.war_goals) == 1
    assert war.war_goals[0].type is WarGoalType.TAKE_REGION
    assert war.war_goals[0].target_region_id == "b_cap"


def test_declare_war_rejects_zero_goals():
    w = _world(_country("a", "A"), _country("b", "B"))
    # 无 war_goals → 引擎静默丢弃（充任兜底；前置 validator 已预防）
    _, events = apply_diplomacy(w, 5, {"a": _cmdset("a", 5, DiplomaticCommand(
        action=DiplomaticAction.DECLARE_WAR, target_country_id="b",
        payload={"casus_belli": "x", "war_goals": []},
    ))})
    assert events == []
    assert w.wars == {}


def test_break_treaty_deactivates_and_reduces_reputation():
    w = _world(_country("a", "A", rep=0.70), _country("b", "B"))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_ALLIANCE, target_country_id="b",
    ))})
    pid = next(iter(w.proposals.keys()))
    apply_diplomacy(w, 2, {"b": _cmdset("b", 2, DiplomaticCommand(
        action=DiplomaticAction.ACCEPT_PROPOSAL, payload={"proposal_id": pid},
    ))})
    aid = next(iter(w.agreements.keys()))
    _, events = apply_diplomacy(w, 3, {"a": _cmdset("a", 3, DiplomaticCommand(
        action=DiplomaticAction.BREAK_TREATY, target_country_id="b",
        payload={"agreement_id": aid},
    ))})
    assert any(e.type == "diplomacy.treaty_broken" for e in events)
    assert w.agreements[aid].active is False
    penalty = w.peace_constants.break_treaty_reputation_penalty
    assert w.countries["a"].diplomatic_reputation == pytest.approx(0.70 - penalty)


def test_break_treaty_by_nonparty_is_noop():
    w = _world(_country("a", "A"), _country("b", "B"), _country("c", "C", rep=0.60))
    apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_ALLIANCE, target_country_id="b",
    ))})
    pid = next(iter(w.proposals.keys()))
    apply_diplomacy(w, 2, {"b": _cmdset("b", 2, DiplomaticCommand(
        action=DiplomaticAction.ACCEPT_PROPOSAL, payload={"proposal_id": pid},
    ))})
    aid = next(iter(w.agreements.keys()))
    _, events = apply_diplomacy(w, 3, {"c": _cmdset("c", 3, DiplomaticCommand(
        action=DiplomaticAction.BREAK_TREATY, target_country_id="a",
        payload={"agreement_id": aid},
    ))})
    assert events == []
    assert w.agreements[aid].active is True
    assert w.countries["c"].diplomatic_reputation == pytest.approx(0.60)


def test_secret_proposal_visibility_restricted_to_parties():
    w = _world(_country("a", "A"), _country("b", "B"), _country("c", "C"))
    _, events = apply_diplomacy(w, 1, {"a": _cmdset("a", 1, DiplomaticCommand(
        action=DiplomaticAction.PROPOSE_ALLIANCE, target_country_id="b",
        payload={"is_secret": True},
    ))})
    ev = events[0]
    assert ev.visibility.mode == "restricted"
    assert set(ev.visibility.country_ids) == {"a", "b"}
    assert not ev.visibility.is_visible_to("c")


def test_deterministic_order_by_country_id():
    w = _world(_country("a", "A"), _country("b", "B"), _country("c", "C"))
    cmds = {
        "c": _cmdset("c", 1, DiplomaticCommand(
            action=DiplomaticAction.SEND_PUBLIC_MESSAGE, target_country_id="a",
            payload={"text": "c-first"})),
        "a": _cmdset("a", 1, DiplomaticCommand(
            action=DiplomaticAction.SEND_PUBLIC_MESSAGE, target_country_id="b",
            payload={"text": "a-first"})),
        "b": _cmdset("b", 1, DiplomaticCommand(
            action=DiplomaticAction.SEND_PUBLIC_MESSAGE, target_country_id="c",
            payload={"text": "b-first"})),
    }
    _, events = apply_diplomacy(w, 1, cmds)
    # 字典序 a → b → c
    assert [e.actor_country_ids[0] for e in events] == ["a", "b", "c"]
    # 同回合 sequence 递增
    seqs = [e.sequence for e in events]
    assert seqs == sorted(seqs)


def test_two_diplomatic_actions_both_execute():
    w = _world(_country("a", "A"), _country("b", "B"))
    cmd = _cmdset("a", 1,
        DiplomaticCommand(action=DiplomaticAction.SEND_PUBLIC_MESSAGE,
                          target_country_id="b", payload={"text": "hello"}),
        DiplomaticCommand(action=DiplomaticAction.PROPOSE_TRADE,
                          target_country_id="b"),
    )
    _, events = apply_diplomacy(w, 1, {"a": cmd})
    types = [e.type for e in events]
    assert types == ["diplomacy.public_message", "diplomacy.proposal_created"]
    assert len(w.proposals) == 1

# ============================================================= D-219 结构化承诺

def _promise_terms(*, due_turn: int, fulfillment: dict) -> dict:
    return {
        "duration": 10,
        "promise": {
            "due_turn": due_turn,
            "summary": "履行正式承诺",
            "fulfillment": fulfillment,
        },
    }


def _propose_and_accept_promise(world, *, terms: dict, accept_turn: int = 2):
    propose = _cmdset(
        "a", 1,
        DiplomaticCommand(
            action=DiplomaticAction.PROPOSE_TRADE,
            target_country_id="b",
            payload={"terms": terms, "content": "这段自由文本绝不能生成承诺"},
        ),
    )
    _, proposed_events = apply_diplomacy(world, 1, {"a": propose})
    proposal = next(iter(world.proposals.values()))
    accept = _cmdset(
        "b", accept_turn,
        DiplomaticCommand(
            action=DiplomaticAction.ACCEPT_PROPOSAL,
            payload={"proposal_id": proposal.id},
        ),
    )
    _, accepted_events = apply_diplomacy(world, accept_turn, {"b": accept})
    return proposal, proposed_events, accepted_events


def test_d219_only_valid_terms_promise_opens_on_actual_acceptance_once():
    from app.domain.relations_ledger import (
        LedgerKind, derive_proposal_promise_entry_id, relation_ledger,
    )

    w = _world(_country("a", "A"), _country("b", "B"))
    terms = _promise_terms(
        due_turn=4,
        fulfillment={"type": "TREASURY_AT_LEAST", "value": 1200},
    )
    propose = _cmdset(
        "a", 1,
        DiplomaticCommand(
            action=DiplomaticAction.PROPOSE_TRADE,
            target_country_id="b",
            payload={"terms": terms},
        ),
    )
    apply_diplomacy(w, 1, {"a": propose})
    proposal = next(iter(w.proposals.values()))
    assert w.relation_ledger == {}

    accept = _cmdset(
        "b", 2,
        DiplomaticCommand(
            action=DiplomaticAction.ACCEPT_PROPOSAL,
            payload={"proposal_id": proposal.id},
        ),
    )
    _, events = apply_diplomacy(w, 2, {"b": accept})
    ledger = relation_ledger(w, "a", "b")
    assert ledger is not None
    promises = [item for item in ledger.entries if item.kind is LedgerKind.PROMISE]
    assert len(promises) == 1
    promise = promises[0]
    assert promise.entry_id == derive_proposal_promise_entry_id(proposal.id, "b")
    assert promise.from_country_id == "a" and promise.to_country_id == "b"
    assert promise.summary == "履行正式承诺"
    assert promise.note == '{"type":"TREASURY_AT_LEAST","value":1200.0}'
    assert "diplomacy.promise_opened" in [event.type for event in events]

    # 已终态提案重放：既不重复条约，也不重复 PROMISE。
    apply_diplomacy(w, 2, {"b": accept})
    assert len([item for item in ledger.entries if item.kind is LedgerKind.PROMISE]) == 1


def test_d219_invalid_unknown_and_free_text_promises_never_open():
    from app.domain.relations_ledger import LedgerKind

    w = _world(_country("a", "A"), _country("b", "B"))
    proposal, proposed_events, accepted_events = _propose_and_accept_promise(
        w,
        terms=_promise_terms(
            due_turn=3,
            fulfillment={"type": "UNKNOWN_FUTURE_KIND", "value": 1},
        ),
    )
    assert "promise" not in proposal.terms
    event = next(event for event in proposed_events if event.type == "diplomacy.proposal_created")
    assert event.numeric_impact["promise_terms_error"] == "INVALID_PROMISE_TERMS"
    assert "diplomacy.promise_opened" not in [item.type for item in accepted_events]
    assert all(
        item.kind is not LedgerKind.PROMISE
        for ledger in w.relation_ledger.values()
        for item in ledger.entries
    )

    # 有“承诺”措辞但没有 terms.promise，同样不得从 content 推断。
    w2 = _world(_country("a", "A"), _country("b", "B"))
    proposal2, _, events2 = _propose_and_accept_promise(w2, terms={"duration": 10})
    assert proposal2.content and "绝不能生成承诺" in proposal2.content
    assert "diplomacy.promise_opened" not in [item.type for item in events2]
    assert w2.relation_ledger == {}


def test_d219_fulfilled_pending_and_broken_settlements_are_replay_safe():
    from app.domain.relations_ledger import (
        LedgerKind, ledger_rules, mark_fulfilled_promises,
        relation_ledger, settle_due_promises,
    )

    # 达标后先机械标记，再结清成同向 GRATITUDE，重放不重复。
    kept = _world(_country("a", "A"), _country("b", "B"))
    kept.ruleset_id = "classical"
    kept.countries["a"].treasury = 1000
    _propose_and_accept_promise(
        kept,
        terms=_promise_terms(
            due_turn=5,
            fulfillment={"type": "TREASURY_AT_LEAST", "value": 900},
        ),
    )
    kept_ledger = relation_ledger(kept, "a", "b")
    assert kept_ledger is not None
    promise = kept_ledger.entries[0]
    assert mark_fulfilled_promises(kept, 2) == (promise.entry_id,)
    outcomes = settle_due_promises(kept, 2, ledger_rules(kept))
    assert len(outcomes) == 1 and outcomes[0].broken is False
    assert promise.settled_turn == 2
    assert [item.kind for item in kept_ledger.entries].count(LedgerKind.GRATITUDE) == 1
    assert mark_fulfilled_promises(kept, 2) == ()
    assert settle_due_promises(kept, 2, ledger_rules(kept)) == ()

    # 未履约但未到期保持 pending；逾期后生成反向 GRUDGE，稳定债 T+1 兑现一次。
    broken = _world(_country("a", "A"), _country("b", "B"))
    broken.ruleset_id = "classical"
    broken.countries["a"].treasury = 100
    _propose_and_accept_promise(
        broken,
        terms=_promise_terms(
            due_turn=3,
            fulfillment={"type": "TREASURY_AT_LEAST", "value": 900},
        ),
    )
    broken_ledger = relation_ledger(broken, "a", "b")
    assert broken_ledger is not None
    promise = broken_ledger.entries[0]
    assert settle_due_promises(broken, 2, ledger_rules(broken)) == ()
    assert promise.settled_turn is None
    outcomes = settle_due_promises(broken, 4, ledger_rules(broken))
    assert len(outcomes) == 1 and outcomes[0].broken is True
    entries = broken_ledger.entries
    grudge = next(item for item in entries if item.kind is LedgerKind.GRUDGE)
    assert grudge.from_country_id == "b" and grudge.to_country_id == "a"
    from app.engine.deferred_effects import apply_deferred_domestic_effects
    before = broken.countries["a"].stability
    _, early = apply_deferred_domestic_effects(broken, 4)
    assert early == []
    _, applied = apply_deferred_domestic_effects(broken, 5)
    assert applied and broken.countries["a"].stability < before
    _, replayed = apply_deferred_domestic_effects(broken, 5)
    assert replayed == []
    assert settle_due_promises(broken, 5, ledger_rules(broken)) == ()
