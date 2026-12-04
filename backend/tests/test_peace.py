"""Step 8 Package G：peace 引擎单测（施工文档 §11.19 / §11.20 / §3.2.4）。"""
from __future__ import annotations

from app.domain.enums import (
    EventDomain, ProposalStatus, RegionControlStatus, TreatyType, TurnPhase,
    WarGoalType, WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.models import Agreement, Proposal, WarGoal
from app.engine.peace import apply_peace
from tests._step8_helpers import bare_world, country, make_war, region


_PROPOSE_PEACE = "PROPOSE_PEACE"


def _accepted_event(pid, war_id, sim_id="sim_step8", turn=5):
    return DomainEvent(
        simulation_id=sim_id, turn=turn, sequence=0,
        phase=TurnPhase.DIPLOMACY, domain=EventDomain.DIPLOMACY,
        type="diplomacy.proposal_accepted",
        actor_country_ids=["a"], subject_ids=[pid, war_id],
        description="",
        numeric_impact={"proposal_id": pid, "type": _PROPOSE_PEACE, "war_id": war_id},
        visibility=EventVisibility.public(),
    )


def _peace_setup(*, territorial=("b1",), reparations=0, regime_pressure=False,
                 ceasefire_now=True, treasury_a=500, treasury_b=1000,
                 stability_b=0.60, extra_regions=None,
                 war_goals=None, extra_regions_owner="b"):
    a = country("a", treasury=treasury_a)
    b = country("b", treasury=treasury_b, stability=stability_b)
    regs = [region("a1", "a"), region("b1", "b", controller="a", occ_turns=2)]
    if extra_regions:
        for rid in extra_regions:
            regs.append(region(rid, extra_regions_owner, controller="a", occ_turns=1))
    war = make_war(goals=war_goals or [
        WarGoal(type=WarGoalType.TAKE_REGION,
                target_country_id="b", target_region_id="b1"),
    ])
    prop = Proposal(
        id="prop_peace_1", type=_PROPOSE_PEACE,
        sender="a", recipients=["b"],
        terms={"war_id": "war1",
               "territorial_terms": list(territorial),
               "reparations": reparations,
               "regime_pressure": regime_pressure,
               "ceasefire_now": ceasefire_now},
        status=ProposalStatus.ACCEPTED,
        created_turn=4, expires_turn=10,
    )
    ag = Agreement(id="treaty_peace_1", type=TreatyType.PEACE,
                   parties=["a", "b"], start_turn=5, active=True)
    w = bare_world([a, b], regs,
                   wars={"war1": war},
                   proposals={prop.id: prop},
                   agreements={ag.id: ag})
    return w, prop, ag


def test_peace_transfers_territory_and_ends_war():
    w, prop, _ = _peace_setup()
    _, events = apply_peace(w, 5, cur_events=[_accepted_event(prop.id, "war1")])
    r = w.regions["b1"]
    assert r.owner_country_id == "a"
    assert r.controller_country_id == "a"
    assert r.control_status is RegionControlStatus.NORMAL
    assert r.occupation_turns == 0
    assert w.wars["war1"].status is WarStatus.ENDED
    assert w.wars["war1"].end_turn == 5
    assert any(e.type == "war.territory_transferred" for e in events)
    assert any(e.type == "war.ended" for e in events)


def test_peace_rejects_when_extra_regions_over_limit():
    w, prop, ag = _peace_setup(
        territorial=("b1", "b2", "b3"),
        extra_regions=("b2", "b3"),   # 2 extra > 上限 1
    )
    _, events = apply_peace(w, 5, cur_events=[_accepted_event(prop.id, "war1")])
    assert w.proposals[prop.id].status is ProposalStatus.REJECTED
    assert w.wars["war1"].status is WarStatus.ACTIVE
    assert w.regions["b1"].owner_country_id == "b"
    assert w.agreements[ag.id].active is False
    rej = [e for e in events if e.type == "diplomacy.peace_rejected_overreach"]
    assert rej and rej[0].numeric_impact["code"] == "PEACE_TERMS_EXCEED_GOALS"


def test_peace_overreach_by_one_reduces_reputation():
    w, prop, _ = _peace_setup(
        territorial=("b1", "b2"),
        extra_regions=("b2",),   # 1 extra，在阈值内：惩罚不拒
    )
    before_rep = w.countries["a"].diplomatic_reputation
    _, events = apply_peace(w, 5, cur_events=[_accepted_event(prop.id, "war1")])
    assert w.wars["war1"].status is WarStatus.ENDED
    assert w.regions["b2"].owner_country_id == "a"
    over = [e for e in events if e.type == "diplomacy.peace_overreach"]
    assert over
    assert abs(before_rep - w.countries["a"].diplomatic_reputation - 0.05) < 1e-9


def test_reparations_clamped_to_cap_and_emits_partial():
    w, prop, _ = _peace_setup(reparations=10000, treasury_b=1000)   # cap = 500
    _, events = apply_peace(w, 5, cur_events=[_accepted_event(prop.id, "war1")])
    paid = [e for e in events if e.type == "war.reparations_paid"]
    partial = [e for e in events if e.type == "diplomacy.reparations_partial"]
    assert paid and paid[0].numeric_impact["paid"] == 500
    assert partial and partial[0].numeric_impact["shortfall"] == 9500
    assert w.countries["b"].treasury == 500
    assert w.countries["a"].treasury == 500 + 500


def test_regime_pressure_reduces_stability():
    w, prop, _ = _peace_setup(
        regime_pressure=True,
        war_goals=[
            WarGoal(type=WarGoalType.TAKE_REGION,
                    target_country_id="b", target_region_id="b1"),
            WarGoal(type=WarGoalType.REGIME_PRESSURE, target_country_id="b"),
        ],
    )
    before = w.countries["b"].stability
    apply_peace(w, 5, cur_events=[_accepted_event(prop.id, "war1")])
    assert abs(before - w.countries["b"].stability - 0.15) < 1e-9


def test_regime_pressure_unauthorized_counts_as_overreach():
    w, prop, _ = _peace_setup(
        regime_pressure=True,
        war_goals=[WarGoal(type=WarGoalType.TAKE_REGION,
                            target_country_id="b", target_region_id="b1")],
    )
    before_rep = w.countries["a"].diplomatic_reputation
    apply_peace(w, 5, cur_events=[_accepted_event(prop.id, "war1")])
    assert abs(before_rep - w.countries["a"].diplomatic_reputation - 0.05) < 1e-9


def test_peace_engine_is_only_owner_change_path():
    """只有 PeaceEngine 写 owner_country_id；其他引擎不得改 owner。
    本用例守护全链路调用：只运行 politics/occupation 无 owner 变更。"""
    from app.engine.occupation import apply_occupation
    from app.engine.politics import apply_politics
    w, _, _ = _peace_setup()
    before_owner = {rid: r.owner_country_id for rid, r in w.regions.items()}
    apply_occupation(w, 5)
    apply_politics(w, 5, cur_events=[])
    after_owner = {rid: r.owner_country_id for rid, r in w.regions.items()}
    assert before_owner == after_owner


def test_peace_invalid_when_territory_not_owned_by_recipient():
    w, prop, ag = _peace_setup(territorial=("a1",))   # a1 属于 a 自己
    _, events = apply_peace(w, 5, cur_events=[_accepted_event(prop.id, "war1")])
    assert w.proposals[prop.id].status is ProposalStatus.REJECTED
    assert w.wars["war1"].status is WarStatus.ACTIVE
    assert any(e.type == "diplomacy.peace_invalid" for e in events)


def test_no_peace_event_means_no_execution():
    w, prop, _ = _peace_setup()
    _, events = apply_peace(w, 5, cur_events=[])
    assert events == []
    assert w.wars["war1"].status is WarStatus.ACTIVE
    assert w.regions["b1"].owner_country_id == "b"


def test_ceasefire_now_true_still_ends_war_this_turn():
    w, prop, _ = _peace_setup(ceasefire_now=True)
    apply_peace(w, 5, cur_events=[_accepted_event(prop.id, "war1")])
    assert w.wars["war1"].status is WarStatus.ENDED
    assert w.wars["war1"].end_turn == 5


def test_reparations_over_goal_triggers_overreach():
    w, prop, _ = _peace_setup(
        reparations=200, treasury_b=10000,
        war_goals=[
            WarGoal(type=WarGoalType.TAKE_REGION, target_country_id="b",
                    target_region_id="b1"),
            WarGoal(type=WarGoalType.REPARATIONS, target_country_id="b",
                    reparations_amount=50),
        ],
    )
    before_rep = w.countries["a"].diplomatic_reputation
    _, events = apply_peace(w, 5, cur_events=[_accepted_event(prop.id, "war1")])
    over = [e for e in events if e.type == "diplomacy.peace_overreach"]
    assert over
    assert abs(before_rep - w.countries["a"].diplomatic_reputation - 0.05) < 1e-9


def test_integration_declare_occupy_peace_transfer():
    """Step 8 完成标准：宣战→占领→和平→领土转移全链路。"""
    from app.engine.occupation import apply_occupation
    from app.engine.politics import apply_politics
    from app.engine.peace import apply_peace

    w, prop, ag = _peace_setup()   # war ACTIVE，b1 被 a 占领 2 回合
    assert w.wars["war1"].status is WarStatus.ACTIVE

    # 1) occupation：occupation_turns 递增、扪驻军成本
    apply_occupation(w, 5)
    assert w.regions["b1"].occupation_turns == 3

    # 2) politics：重算 war_score（a 占领一块）
    _, pol_events = apply_politics(w, 5, cur_events=[])
    ws = {e.numeric_impact["country_id"]: e for e in pol_events
          if e.type == "war.score_updated"}
    assert ws["a"].numeric_impact["own_occupies"] == 1

    # 3) peace：开城下书，和约接受→领土转移
    _, pce_events = apply_peace(w, 5,
        cur_events=[_accepted_event(prop.id, "war1")])
    assert w.wars["war1"].status is WarStatus.ENDED
    assert w.wars["war1"].end_turn == 5
    assert w.regions["b1"].owner_country_id == "a"
    assert w.regions["b1"].controller_country_id == "a"
    assert w.regions["b1"].control_status is RegionControlStatus.NORMAL
    assert w.regions["b1"].occupation_turns == 0


def test_capital_occupation_does_not_annihilate_country():
    """Step 8 完成标准：首都被占不灭国（国家实体仍在）。"""
    from app.engine.occupation import apply_occupation
    a = country("a", treasury=10000)
    b = country("b", treasury=100)
    # b_cap 为 b 首都，被 a 占领
    r_cap = region("b_cap", "b", controller="a", pop=100)
    w = bare_world([a, b], [r_cap], wars={"war1": make_war()})
    apply_occupation(w, 5)
    assert "b" in w.countries
    assert w.countries["b"].capital_region_id == "b_cap"
    assert w.regions["b_cap"].owner_country_id == "b"


# ---------------------------------------- 11.19 goal_regions no country filter
from app.engine.peace import apply_peace
from app.domain.enums import DiplomaticAction, ProposalStatus, WarGoalType
from app.domain.models import Proposal, WarGoal
from tests._step8_helpers import bare_world, country, region, make_war, consts


def _make_peace_pkg(world, proposer, responder, territorial, reparations=0, ceasefire=False):
    """Create a PENDING peace proposal in world and return its id."""
    import uuid
    pid = f"prop_{uuid.uuid4().hex[:8]}"
    world.proposals[pid] = Proposal(
        id=pid, type=DiplomaticAction.PROPOSE_PEACE.value,
        sender=proposer, recipients=[responder],
        status=ProposalStatus.PENDING,
        created_turn=1, expires_turn=99, is_secret=False,
        terms={
            "ceasefire_now": ceasefire,
            "territorial_terms": territorial,
            "reparations": reparations,
            "regime_pressure": False,
            "war_id": list(world.wars.keys())[0],
        },
    )
    return pid


def test_peace_goal_regions_no_country_filter():
    """11.19: goal_regions includes all TAKE_REGION goals regardless of target_country.

    When attacker A has war goals for regions owned by both B and C in the same war,
    A's peace claim for all those regions (presented to B) should be within goals
    (not treated as overreach) once the country filter is removed.
    """
    a = country("a")
    b = country("b")
    c = country("c")
    # A controls a1 (originally B's) and c1 (originally C's)
    r_a1 = region("a1", "a", controller="a")
    r_b1 = region("b1", "b", controller="a")  # A occupies B's land
    r_c1 = region("c1", "c", controller="a")  # A occupies C's land
    # War goals include both b1 (target_country=b) and c1 (target_country=c)
    war = make_war("war1", attackers=("a",), defenders=("b", "c"),
                   goals=[
                       WarGoal(type=WarGoalType.TAKE_REGION,
                               target_country_id="b", target_region_id="b1"),
                       WarGoal(type=WarGoalType.TAKE_REGION,
                               target_country_id="c", target_region_id="c1"),
                   ])
    w = bare_world([a, b, c], [r_a1, r_b1, r_c1], wars={"war1": war})
    # Set controller for occupied regions
    w.regions["b1"].controller_country_id = "a"
    w.regions["c1"].controller_country_id = "a"
    # A proposes peace to B, claiming b1 AND c1 (c1 is not B's but is in A's war goals)
    pid = _make_peace_pkg(w, "a", "b", territorial=["b1", "c1"])
    # B accepts (we set status directly to simulate acceptance)
    w.proposals[pid].status = ProposalStatus.ACCEPTED
    _, events = apply_peace(w, 2, cur_events=[w.proposals[pid]])
    # Should NOT be rejected for exceeding goals (c1 is in A's war goals)
    rejected = [e for e in events if e.type == "diplomacy.peace_rejected_overreach"]
    assert len(rejected) == 0, (
        f"Peace was wrongly rejected: c1 is in war goals but country filter blocked it. events={[e.type for e in events]}"
    )
