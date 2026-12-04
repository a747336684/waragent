"""A4 建设层：请求排队、队列推进、完工上线、战时损毁（文档 A §八）。

夹具沿用 A3 的三条惯例：规则包塞进 ``civ._RULESET_CACHE`` 而不落盘（不给 A6 留
一份不知该不该信的假数）；工业产出先全图清零再单格放数，好让产能逐位可预期；
每个用例起手清登记表。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.domain import civ
from app.domain.civ import CivAllocation, WorksRequest
from app.domain.enums import FacilityKind, Terrain, WorksStatus
from app.domain.hexgrid import ensure_hex_grid
from app.domain.models import Simulation
from app.domain.modifiers import (
    ModifierKind,
    ModifierSource,
    register_facility_gate,
    resolve,
    turn_modifiers,
)
from app.domain.ruleset import Ruleset, load_ruleset_by_id
from app.domain.world import WorldState
from app.engine import construction
from app.engine import modifier_providers_world as mpw
from app.engine.civ_world_hooks import advance_construction, apply_war_damage
from app.engine.registry_bootstrap import bootstrap_registries, reset_registries
from app.scenarios.loader import load_scenario, load_scenario_dict

YAML_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"

GRANARY = FacilityKind.GRANARY
WORKSHOP = FacilityKind.WORKSHOP


def _sim(sid: str) -> Simulation:
    return Simulation(
        id=sid,
        scenario_id="default",
        current_turn=0,
        max_turns=10,
        random_seed=42,
    )


def _world_on(sid: str) -> WorldState:
    raw = load_scenario(YAML_PATH).scenario.model_dump(mode="json")
    raw["ruleset_id"] = "classical"
    world = WorldState.from_scenario(_sim(sid), load_scenario_dict(raw).scenario)
    ensure_hex_grid(world)
    return world


def _world_off(sid: str) -> WorldState:
    return WorldState.from_scenario(_sim(sid), load_scenario(YAML_PATH).scenario)


def _fresh() -> None:
    reset_registries()
    civ._RULESET_CACHE.pop("classical", None)


def _terrain_zero() -> dict:
    """六种地形全零。装了 provider 的用例里，地形不许悄悄给产能加料。"""
    return {
        t.value: {"food": 0.0, "industry": 0.0, "gold": 0.0, "facility_slots": 4}
        for t in Terrain
    }


def _spec(**over) -> dict:
    out: dict = {
        "build_years": 4.0,
        "gold_cost": 100,
        "industry_cost": 40,
        "modifiers": {},
    }
    out.update(over)
    return out


def _install(
    *,
    facilities: dict | None = None,
    construction_spec: dict | None = None,
    span: float = 1.0,
    terrain: dict | None = None,
) -> Ruleset:
    payload: dict = {
        "ruleset_id": "classical",
        "turn_span_years": span,
        "works_grant_factor_adopted": 1.0,
        "works_grant_factor_partial": 0.5,
    }
    if facilities is not None:
        payload["facilities"] = facilities
    if construction_spec is not None:
        payload["construction"] = construction_spec
    if terrain is not None:
        payload["terrain_profile"] = terrain
    ruleset = Ruleset.model_validate(payload)
    civ._RULESET_CACHE["classical"] = ruleset
    return ruleset


def _cid(world: WorldState) -> str:
    return sorted(world.countries)[0]


def _other(world: WorldState, cid: str) -> str:
    return sorted(k for k in world.countries if k != cid)[0]


def _cells(world: WorldState, cid: str) -> list[str]:
    return sorted(
        key
        for key, cell in world.hex_grid.items()
        if cell.controller_country_id == cid and key in world.cell_state
    )


def _capacity(world: WorldState, cell_key: str, value: float) -> None:
    """全图工业清零，只在一格放数——产能是逐格现算的，这样才能写死断言。"""
    for state in world.cell_state.values():
        state.base_yields.industry = 0.0
    world.cell_state[cell_key].base_yields.industry = value


def _slots(world: WorldState, key: str, n: int, facilities: list | None = None):
    state = world.cell_state[key]
    state.facility_slots = n
    state.facilities = list(facilities or [])
    return state


def _alloc(gold: float, *, share: float = 0.0, turn: int = 1) -> CivAllocation:
    return CivAllocation(
        turn=turn, works_gold=gold, research_gold=0.0, research_share=share
    )


def _queue(world: WorldState, cid: str) -> dict:
    return {o.cell_key: o for o in world.works_queue.get(cid, [])}


# ------------------------------------------------------------------ A6 发行标定
def test_classical_construction_block_is_calibrated_in_a6() -> None:
    spec = load_ruleset_by_id("classical").construction
    assert spec.facility_damage_chance_per_year == 0.04
    assert spec.order_interrupt_chance_per_year == 0.08


def test_hooks_stay_silent_when_the_ruleset_is_off() -> None:
    _fresh()
    world = _world_off("off")
    assert advance_construction(world, 1) == []
    assert apply_war_damage(world, 1) == []


def test_layer_is_a_noop_while_costs_are_unset() -> None:
    """代价没标定时**整层不动**：入队会让 industry_required=0，
    于是 invested >= required 当场为真，设施在下单那一回合凭空冒出来。"""
    _fresh()
    world = _world_on("noop")
    _install(
        facilities={
            "GRANARY": {
                "build_years": None,
                "gold_cost": None,
                "industry_cost": None,
                "modifiers": {},
            }
        }
    )
    cid = _cid(world)
    key = _cells(world, cid)[0]
    _slots(world, key, 2)
    orders = civ.plan_works(
        world,
        cid,
        [WorksRequest(facility=GRANARY, cell_key=key, priority=1)],
        _alloc(500.0),
    )
    assert orders == []
    assert world.works_queue.get(cid, []) == []
    assert advance_construction(world, 1) == []


# ------------------------------------------------------------------ §8.1 五类拒绝
def test_five_rejection_classes_each_come_back_as_a_blocked_order() -> None:
    """五类拒绝全部返回 BLOCKED 单：绝不抛异常、绝不静默丢弃。"""
    _fresh()
    world = _world_on("reject")
    _install(facilities={"GRANARY": _spec(), "WORKSHOP": _spec()})
    cid = _cid(world)
    mine = _cells(world, cid)
    foreign = sorted(
        key
        for key, cell in world.hex_grid.items()
        if cell.controller_country_id not in ("", cid) and key in world.cell_state
    )
    ok, full, dup, gated = mine[0], mine[1], mine[2], mine[3]
    _slots(world, ok, 2)
    _slots(world, full, 0)
    _slots(world, dup, 2, [GRANARY])
    _slots(world, gated, 2)
    # 只关 WORKSHOP 的门：全关会把其余用例一起打死，那就测不出分类了。
    register_facility_gate(
        lambda world, country_id, facility: facility is not WORKSHOP
    )

    orders = civ.plan_works(
        world,
        cid,
        [
            WorksRequest(facility=GRANARY, cell_key="", priority=1),
            WorksRequest(facility=GRANARY, cell_key="9999,9999", priority=1),
            WorksRequest(facility=GRANARY, cell_key=foreign[0], priority=1),
            WorksRequest(facility=WORKSHOP, cell_key=gated, priority=1),
            WorksRequest(facility=GRANARY, cell_key=dup, priority=1),
            WorksRequest(facility=GRANARY, cell_key=full, priority=1),
        ],
        _alloc(9999.0),
    )

    blocked = [o for o in orders if o.status is WorksStatus.BLOCKED]
    assert len(blocked) == 6
    assert {o.blocked_reason for o in blocked} == {
        civ.BLOCK_UNKNOWN_TARGET,
        civ.BLOCK_NOT_OWNED,
        civ.BLOCK_GATE_LOCKED,
        civ.BLOCK_DUPLICATE,
        civ.BLOCK_SLOTS_FULL,
    }
    # BLOCKED 单只回给内政席看，不进队列——否则下回合会被当成在建工程推进。
    assert world.works_queue.get(cid, []) == []


def test_zero_grant_takes_no_new_orders_but_still_advances_the_queue() -> None:
    """§8.2 第三条：拨付为 0（含君主 REJECTED）不接受新单，
    但在建队列照常推进；「今年没钱」永远不是 BLOCKED 的理由。"""
    _fresh()
    world = _world_on("zero")
    _install(facilities={"GRANARY": _spec(gold_cost=0)})
    cid = _cid(world)
    keys = _cells(world, cid)
    a, b = keys[0], keys[1]
    _slots(world, a, 2)
    _slots(world, b, 2)
    _capacity(world, a, 10.0)
    civ.plan_works(
        world, cid, [WorksRequest(facility=GRANARY, cell_key=a, priority=1)], _alloc(5.0)
    )

    world.civ_allocation[cid] = _alloc(0.0)
    advance_construction(world, 2)
    assert _queue(world, cid)[a].industry_invested == 10.0

    fresh_orders = civ.plan_works(
        world, cid, [WorksRequest(facility=GRANARY, cell_key=b, priority=1)], _alloc(0.0)
    )
    assert fresh_orders == []
    assert b not in _queue(world, cid)


# ------------------------------------------------------------------ §8.2 队列推进
def test_queue_advances_by_priority_and_does_not_average() -> None:
    """依次满足，前面吃饱后面才吃；分到 0 的单**保持在建**，不改判 BLOCKED。"""
    _fresh()
    world = _world_on("order")
    _install(facilities={"GRANARY": _spec(gold_cost=0)})
    cid = _cid(world)
    keys = _cells(world, cid)
    a, b = keys[0], keys[1]
    _slots(world, a, 2)
    _slots(world, b, 2)
    _capacity(world, a, 10.0)
    civ.plan_works(
        world,
        cid,
        [
            WorksRequest(facility=GRANARY, cell_key=a, priority=1),
            WorksRequest(facility=GRANARY, cell_key=b, priority=2),
        ],
        _alloc(9999.0),
    )

    world.civ_allocation[cid] = _alloc(9999.0)
    advance_construction(world, 2)
    queue = _queue(world, cid)
    assert queue[a].industry_invested == 10.0
    assert queue[b].industry_invested == 0.0
    assert queue[b].status is not WorksStatus.BLOCKED
    assert not queue[b].blocked_reason


def test_per_turn_cap_goes_through_turns_for_not_per_turn() -> None:
    """§13.4 不许省的用例：工期是**时长**，必须走 ``turns_for()``。

    span=5、build_years=10 → turns_for=2 → 每回合上限 40/2=20。
    误用 ``per_turn`` 会得到 40/(10×5)=0.8——classical 的 span 恰好是 1.0，
    所以在默认包里这个方向错误根本看不出来。
    """
    _fresh()
    world = _world_on("span")
    _install(
        facilities={"GRANARY": _spec(build_years=10.0, gold_cost=0)},
        span=5.0,
    )
    cid = _cid(world)
    key = _cells(world, cid)[0]
    _slots(world, key, 2)
    _capacity(world, key, 500.0)
    civ.plan_works(
        world,
        cid,
        [WorksRequest(facility=GRANARY, cell_key=key, priority=1)],
        _alloc(9999.0),
    )

    world.civ_allocation[cid] = _alloc(9999.0)
    advance_construction(world, 2)
    assert _queue(world, cid)[key].industry_invested == 20.0


def test_research_share_splits_capacity_exactly_once() -> None:
    """双花根除：产能在 UPKEEP 劈一次，建设只能花 (1 − research_share) 那一半，
    没花完的不回流研究、也不跨回合结转。"""
    _fresh()
    world = _world_on("share")
    _install(facilities={"GRANARY": _spec(build_years=1.0, gold_cost=0)})
    cid = _cid(world)
    keys = _cells(world, cid)
    a, b = keys[0], keys[1]
    _slots(world, a, 2)
    _slots(world, b, 2)
    _capacity(world, a, 100.0)
    civ.plan_works(
        world,
        cid,
        [
            WorksRequest(facility=GRANARY, cell_key=a, priority=1),
            WorksRequest(facility=GRANARY, cell_key=b, priority=2),
        ],
        _alloc(9999.0),
    )

    world.civ_allocation[cid] = _alloc(9999.0, share=0.25)
    advance_construction(world, 2)
    queue = _queue(world, cid)
    # 可用产能 100 × (1 − 0.25) = 75；头一单吃满 40 完工，第二单只剩 35。
    assert queue[a].status is WorksStatus.COMPLETED
    assert queue[b].industry_invested == 35.0


def test_treasury_actually_pays_for_the_works() -> None:
    """金币真扣库房。不扣的话建设就是免费的，A6 的成本杠杆等于废掉。"""
    _fresh()
    world = _world_on("gold")
    _install(facilities={"GRANARY": _spec()})
    cid = _cid(world)
    key = _cells(world, cid)[0]
    _slots(world, key, 2)
    _capacity(world, key, 10.0)
    civ.plan_works(
        world,
        cid,
        [WorksRequest(facility=GRANARY, cell_key=key, priority=1)],
        _alloc(9999.0),
    )

    before = world.countries[cid].treasury
    world.civ_allocation[cid] = _alloc(9999.0)
    advance_construction(world, 2)
    # 单价 = 100 金 / 40 产能 = 2.5；投 10 产能 → 花 25 金。
    assert world.countries[cid].treasury == max(0, before - 25)


@pytest.mark.parametrize("allocation_turn", [None, 1, 3, 4])
def test_d217_construction_rejects_missing_stale_same_and_future_allocations(
    allocation_turn: int | None,
) -> None:
    _fresh()
    world = _world_on(f"d217-construction-{allocation_turn}")
    _install(facilities={"GRANARY": _spec(gold_cost=100)})
    cid = _cid(world)
    key = _cells(world, cid)[0]
    _slots(world, key, 2)
    _capacity(world, key, 10.0)
    civ.plan_works(
        world, cid,
        [WorksRequest(facility=GRANARY, cell_key=key, priority=1)],
        _alloc(9999.0, turn=1),
    )
    if allocation_turn is None:
        world.civ_allocation.pop(cid, None)
    else:
        world.civ_allocation[cid] = _alloc(9999.0, turn=allocation_turn)
    before_treasury = world.countries[cid].treasury
    before_progress = _queue(world, cid)[key].industry_invested

    assert advance_construction(world, 3) == []
    assert _queue(world, cid)[key].industry_invested == before_progress
    assert world.countries[cid].treasury == before_treasury


# ------------------------------------------------------------------ §8.3 完工上线
def test_completed_facility_shows_up_as_a_facility_modifier_next_turn() -> None:
    """DoD：完工的设施下一回合出现在 ``ResolvedValue.applied`` 里。"""
    _fresh()
    bootstrap_registries()
    world = _world_on("done")
    ruleset = _install(
        facilities={
            "GRANARY": _spec(
                build_years=1.0,
                gold_cost=0,
                modifiers={"FOOD_YIELD": {"add": 2.0}},
            )
        },
        terrain=_terrain_zero(),
    )
    cid = _cid(world)
    key = _cells(world, cid)[0]
    _slots(world, key, 2)
    _capacity(world, key, 100.0)

    # provider 层有**另一个**规则包入口：``modifier_providers_world._ruleset_of()``
    # 走 ``load_ruleset_by_id`` 直读磁盘，不看 ``civ._RULESET_CACHE``。只塞 civ 的缓存
    # 只能管到 plan_works / 产能 / 队列推进，管不到设施修正项的产出——而磁盘上
    # 的 classical 在 A6 之前 ``modifiers`` 是空的，所以这里必须同时替换 provider 层。
    original = mpw._ruleset_of
    mpw._ruleset_of = lambda _world, _r=ruleset: _r
    try:
        civ.plan_works(
            world,
            cid,
            [WorksRequest(facility=GRANARY, cell_key=key, priority=1)],
            _alloc(9999.0),
        )

        world.civ_allocation[cid] = _alloc(9999.0)
        advance_construction(world, 2)
        assert _queue(world, cid)[key].status is WorksStatus.COMPLETED
        assert GRANARY in world.cell_state[key].facilities

        mods = turn_modifiers(world, 3)
        assert any(
            m.source is ModifierSource.FACILITY
            and m.source_id == GRANARY.value
            and m.scope_id == key
            for m in mods
        )
        resolved = resolve(
            1.0,
            ModifierKind.FOOD_YIELD,
            civ.cell_scope_chain(world.hex_grid[key]),
            mods,
            ruleset,
        )
        assert any(m.source is ModifierSource.FACILITY for m in resolved.applied)
        assert resolved.value == 3.0
    finally:
        mpw._ruleset_of = original


def test_completion_on_a_lost_cell_is_cancelled_and_nothing_is_refunded() -> None:
    """完工那一刻格子已经丢了 → CANCELLED，已投入产能不退（§8.4）。"""
    _fresh()
    world = _world_on("lost")
    _install(facilities={"GRANARY": _spec(gold_cost=0)})
    cid = _cid(world)
    keys = _cells(world, cid)
    target, engine_cell = keys[0], keys[1]
    _slots(world, target, 2)
    civ.plan_works(
        world,
        cid,
        [WorksRequest(facility=GRANARY, cell_key=target, priority=1)],
        _alloc(9999.0),
    )
    order = world.works_queue[cid][0]
    order.industry_invested = 39.0
    # 产能放在另一格上：目标格马上要易手，产能不能跟着一起消失。
    _capacity(world, engine_cell, 50.0)
    world.hex_grid[target].controller_country_id = _other(world, cid)

    world.civ_allocation[cid] = _alloc(9999.0)
    advance_construction(world, 2)
    done = _queue(world, cid)[target]
    assert done.status is WorksStatus.CANCELLED
    assert GRANARY not in world.cell_state[target].facilities
    assert done.industry_invested >= 39.0


# ------------------------------------------------------------------ §8.4 战时损毁
def test_war_damage_is_a_noop_without_the_knobs() -> None:
    _fresh()
    world = _world_on("nodmg")
    _install(facilities={"GRANARY": _spec()})
    cid = _cid(world)
    key = _cells(world, cid)[0]
    _slots(world, key, 2, [GRANARY])
    world.hex_grid[key].controller_country_id = _other(world, cid)
    assert construction.apply_facility_war_damage(world, 3) == []
    assert GRANARY in world.cell_state[key].facilities


def test_war_damage_only_touches_contested_cells() -> None:
    _fresh()
    world = _world_on("dmg")
    _install(
        facilities={"GRANARY": _spec()},
        construction_spec={
            "facility_damage_chance_per_year": 1.0,
            "order_interrupt_chance_per_year": 0.0,
        },
    )
    cid = _cid(world)
    keys = _cells(world, cid)
    safe, hot = keys[0], keys[1]
    _slots(world, safe, 2, [GRANARY])
    _slots(world, hot, 2, [GRANARY])
    world.hex_grid[hot].controller_country_id = _other(world, cid)

    apply_war_damage(world, 3)
    assert GRANARY in world.cell_state[safe].facilities
    assert GRANARY not in world.cell_state[hot].facilities


def test_war_damage_is_reproducible_for_the_same_seed() -> None:
    """同种子同结果：损毁走 ``civ_rng``，不许碰全局 random。"""

    def run() -> dict:
        _fresh()
        world = _world_on("repro")
        _install(
            facilities={"GRANARY": _spec(), "WORKSHOP": _spec()},
            construction_spec={
                "facility_damage_chance_per_year": 0.5,
                "order_interrupt_chance_per_year": 0.5,
            },
        )
        cid = _cid(world)
        intruder = _other(world, cid)
        for key in _cells(world, cid)[:6]:
            _slots(world, key, 3, [GRANARY, WORKSHOP])
            world.hex_grid[key].controller_country_id = intruder
        apply_war_damage(world, 5)
        return {
            key: sorted(f.value for f in state.facilities)
            for key, state in world.cell_state.items()
        }

    assert run() == run()


def test_interrupted_order_keeps_its_invested_industry() -> None:
    """在建工程被打断 → BLOCKED + WAR_INTERRUPTED，已投入产能不退。

    §8.2 说 BLOCKED 只给五类拒绝，§8.4 说被打断的单退回 BLOCKED——两处字面
    冲突（D-148）。裁断：§8.2 针对的是「今年没钱」，打断另立理由码。
    """
    _fresh()
    world = _world_on("cut")
    _install(
        facilities={"GRANARY": _spec(gold_cost=0)},
        construction_spec={
            "facility_damage_chance_per_year": 0.0,
            "order_interrupt_chance_per_year": 1.0,
        },
    )
    cid = _cid(world)
    key = _cells(world, cid)[0]
    _slots(world, key, 2)
    civ.plan_works(
        world,
        cid,
        [WorksRequest(facility=GRANARY, cell_key=key, priority=1)],
        _alloc(9999.0),
    )
    order = world.works_queue[cid][0]
    order.industry_invested = 15.0
    world.hex_grid[key].controller_country_id = _other(world, cid)

    apply_war_damage(world, 4)
    assert order.status is WorksStatus.BLOCKED
    assert order.blocked_reason == construction.WAR_INTERRUPTED
    assert order.industry_invested == 15.0


def test_facility_war_damage_events_continue_the_population_sequence() -> None:
    """两段拼接的序号必须连续：编排器按 ``sequence`` 排事件，碰号会覆盖。"""
    _fresh()
    world = _world_on("seq")
    _install(
        facilities={"GRANARY": _spec()},
        construction_spec={
            "facility_damage_chance_per_year": 1.0,
            "order_interrupt_chance_per_year": 0.0,
        },
    )
    cid = _cid(world)
    intruder = _other(world, cid)
    for key in _cells(world, cid)[:3]:
        _slots(world, key, 2, [GRANARY])
        world.hex_grid[key].controller_country_id = intruder

    events = apply_war_damage(world, 6, 20)
    assert events
    assert [e.sequence for e in events] == list(range(20, 20 + len(events)))
