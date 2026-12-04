"""A5 贸易与封锁层：路线成立、封锁三态、收入与投影（文档 A §九）。

夹具沿用 A3/A4 的三条惯例：规则包塞进 ``civ._RULESET_CACHE`` 而不落盘（不给 A6
留一份不知该不该信的假数）；每个用例起手清登记表；期望值尽量按运行时算出来，
不硬编码地图细节（D-121 的精神）。

另有一条本文件特有的讲究：凡是「先跑一遍拿到路径、再据此布置封锁国」的写法都是
刻意的。封锁国若控制了路径上的格，宣战会改变通行性从而改路——那样测出来的是
绕路，不是封锁。``_blockade_candidates`` 因此只挑不据守路径格的第三国。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.domain import civ
from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.enums import (
    FacilityKind,
    MilitaryAction,
    RouteStatus,
    TreatyType,
    WarGoalType,
    WarStatus,
)
from app.domain.hexgrid import ensure_hex_grid, grid_neighbors, hex_distance
from app.domain.models import Agreement, Simulation, War, WarGoal
from app.domain.ruleset import Ruleset, load_ruleset_by_id
from app.domain.world import WorldState
from app.engine import trade
from app.engine.civ_world_hooks import apply_trade_turn
from app.engine.hexwar import apply_blockade_commands
from app.engine.registry_bootstrap import reset_registries
from app.scenarios.loader import load_scenario, load_scenario_dict

YAML_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"

MARKET = FacilityKind.MARKET

TRADE_ON: dict = {
    "base_route_value": 100.0,
    "length_factor_per_step": 0.0,
    "blockaded_income_factor": 0.25,
}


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


def _install(trade_spec: dict | None) -> Ruleset:
    payload: dict = {
        "ruleset_id": "classical",
        "turn_span_years": 1.0,
        "works_grant_factor_adopted": 1.0,
        "works_grant_factor_partial": 0.5,
    }
    if trade_spec is not None:
        payload["trade"] = trade_spec
    ruleset = Ruleset.model_validate(payload)
    civ._RULESET_CACHE["classical"] = ruleset
    return ruleset


def _prep(world: WorldState) -> None:
    """把世界清成一张白纸，再单格放 MARKET / 驻军。

    坐坑记录：``scenarios/default_world.yaml`` **自带**五份条约，其中 trade_ac、
    trade_fg 是通商条约。不清就会凭空多出两条路线，「一对国家一条路线」之类的断言
    全部对不上，而且 ``trade_routes[0]`` 拿到的是别人家的商路。驻军也得清：否则
    OPEN 基线可能一开局就已经被某个无关的驻军封住了。
    """
    world.agreements.clear()
    world.wars.clear()
    world.trade_routes = []
    world.blockades.clear()
    for cell in world.hex_grid.values():
        cell.garrison = 0
    for state in world.cell_state.values():
        state.facilities = []


def _pair(world: WorldState) -> tuple[str, str]:
    ids = sorted(world.countries)
    return ids[0], ids[1]


def _cells(world: WorldState, cid: str) -> list[str]:
    return sorted(
        key
        for key, cell in world.hex_grid.items()
        if cell.controller_country_id == cid and key in world.cell_state
    )


def _markets(world: WorldState, *keys: str) -> None:
    for key in keys:
        world.cell_state[key].facilities = [MARKET]


def _treaty(
    world: WorldState,
    a: str,
    b: str,
    *,
    tid: str = "ag-1",
    active: bool = True,
    start_turn: int = 0,
    end_turn: int | None = None,
) -> None:
    world.agreements[tid] = Agreement(
        id=tid,
        type=TreatyType.TRADE,
        parties=[a, b],
        start_turn=start_turn,
        end_turn=end_turn,
        active=active,
    )


def _war(
    world: WorldState,
    a: str,
    b: str,
    *,
    wid: str = "w-1",
    status: WarStatus = WarStatus.ACTIVE,
) -> None:
    world.wars[wid] = War(
        id=wid,
        attackers=[a],
        defenders=[b],
        casus_belli="fixture",
        war_goals=[
            WarGoal(type=WarGoalType.REGIME_PRESSURE, target_country_id=b)
        ],
        start_turn=0,
        status=status,
    )


def _open_route(world: WorldState, turn: int = 1) -> tuple[str, str, list]:
    """两国各一个 MARKET 端点 + 一份通商条约 → 一条 OPEN 路线。"""
    a, b = _pair(world)
    _treaty(world, a, b)
    _markets(world, _cells(world, a)[0], _cells(world, b)[0])
    events = apply_trade_turn(world, turn)
    return a, b, events


def _blockade_command(world: WorldState, country_id: str, route_id: str, turn: int):
    command = TurnCommandSet(
        turn=turn,
        country_id=country_id,
        military=[MilitaryCommand(action=MilitaryAction.BLOCKADE, target_id=route_id)],
        source_agent_call_id=f"blockade-{country_id}-{turn}",
    )
    return apply_blockade_commands(world, turn, {country_id: command})


def _blockade_candidates(
    world: WorldState, path: list[str], exclude: set[str]
) -> dict[str, str]:
    """第三国 → 它与路径相邻、且不在路径上的一格。

    只收「不控制任何路径格」的国家：这样对它宣战不会改变路径的通行性，
    路线才会稳稳留在原地等着被封锁（否则测的是绕路）。
    """
    on_path = {
        world.hex_grid[k].controller_country_id for k in path if k in world.hex_grid
    }
    out: dict[str, str] = {}
    for key in path:
        cell = world.hex_grid.get(key)
        if cell is None:
            continue
        for nb in sorted(grid_neighbors(world.hex_grid, cell), key=lambda c: c.key):
            cid = nb.controller_country_id
            if not cid or cid in exclude or cid in on_path or nb.key in path:
                continue
            out.setdefault(cid, nb.key)
    return out


# ------------------------------------------------------------------ A6 发行标定
def test_classical_trade_block_is_calibrated_in_a6() -> None:
    spec = load_ruleset_by_id("classical").trade
    assert spec.base_route_value == 30.0
    assert spec.length_factor_per_step == 0.015
    assert spec.blockaded_income_factor == 0.35


def test_hook_stays_silent_when_the_ruleset_is_off() -> None:
    _fresh()
    world = _world_off("t-off")
    assert apply_trade_turn(world, 1) == []
    assert trade.trade_layer_ready(world) is False
    assert trade.country_route_income(world, sorted(world.countries)[0], 1) == (0.0, 0)


def test_layer_is_a_noop_while_any_knob_is_unset() -> None:
    """缺一个旋钮就整层不动：少一个因子的收入公式在 A6 标定时极难看出是哪一环断了。"""
    _fresh()
    world = _world_on("t-noop")
    _install(
        {
            "base_route_value": 100.0,
            "length_factor_per_step": None,
            "blockaded_income_factor": 0.25,
        }
    )
    _prep(world)
    a, b = _pair(world)
    _treaty(world, a, b)
    _markets(world, _cells(world, a)[0], _cells(world, b)[0])
    assert trade.trade_layer_ready(world) is False
    assert apply_trade_turn(world, 1) == []
    assert world.trade_routes == []


# ------------------------------------------------------------------ §9.1 三条件
def test_a_trade_treaty_is_required() -> None:
    _fresh()
    world = _world_on("t-treaty")
    _install(TRADE_ON)
    _prep(world)
    a, b = _pair(world)
    _markets(world, _cells(world, a)[0], _cells(world, b)[0])
    assert apply_trade_turn(world, 1) == []
    assert world.trade_routes == []

    _treaty(world, a, b)
    events = apply_trade_turn(world, 1)
    assert len(world.trade_routes) == 1
    assert [e.type for e in events] == [trade.ROUTE_OPENED_EVENT_TYPE]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"active": False},
        {"end_turn": 0},
        {"start_turn": 5},
    ],
)
def test_a_treaty_that_is_not_in_force_carries_no_route(kwargs: dict) -> None:
    _fresh()
    world = _world_on("t-force")
    _install(TRADE_ON)
    _prep(world)
    a, b = _pair(world)
    _treaty(world, a, b, **kwargs)
    _markets(world, _cells(world, a)[0], _cells(world, b)[0])
    assert apply_trade_turn(world, 1) == []
    assert world.trade_routes == []


def test_war_between_the_partners_severs_the_route_but_a_ceasefire_does_not() -> None:
    """口径只认 ACTIVE 战争，且只读 ``world.wars``——历史账里的旧仇不该永久断商路。"""
    _fresh()
    world = _world_on("t-war")
    _install(TRADE_ON)
    _prep(world)
    a, b, _ = _open_route(world)
    assert len(world.trade_routes) == 1

    _war(world, a, b, status=WarStatus.CEASEFIRE)
    apply_trade_turn(world, 2)
    assert len(world.trade_routes) == 1

    _war(world, a, b, status=WarStatus.ACTIVE)
    events = apply_trade_turn(world, 3)
    assert world.trade_routes == []
    assert [e.type for e in events] == [trade.ROUTE_SEVERED_EVENT_TYPE]


# ------------------------------------------------------------------ §9.1 端点与 route_id
def test_endpoint_takes_the_market_cell_and_breaks_ties_by_key() -> None:
    _fresh()
    world = _world_on("t-endpoint")
    _install(TRADE_ON)
    _prep(world)
    a, b = _pair(world)
    _treaty(world, a, b)
    mine = _cells(world, a)
    # 甲有两格各一个 MARKET：并列取 hex_key 最小者，否则同一存档两次重放会得到
    # 两个不同的 route_id。
    _markets(world, mine[0], mine[1], _cells(world, b)[0])
    apply_trade_turn(world, 1)
    route = world.trade_routes[0]
    assert route.path_cell_keys[0] == mine[0]
    assert route.path_cell_keys[-1] == _cells(world, b)[0]


def test_route_id_is_reproducible_and_one_route_per_pair_key() -> None:
    _fresh()
    world = _world_on("t-id")
    _install(TRADE_ON)
    _prep(world)
    a, b, _ = _open_route(world)
    route = world.trade_routes[0]
    path = list(route.path_cell_keys)
    assert route.route_id == civ.derive_route_id(civ.pair_key(a, b), path[0], path[-1])
    assert route.pair_key == civ.pair_key(a, b)

    # 再签一份通商条约：不叠加、不重复成路（D-A5-02 的落地方式）。
    _treaty(world, a, b, tid="ag-2")
    events = apply_trade_turn(world, 2)
    assert len(world.trade_routes) == 1
    assert world.trade_routes[0].route_id == route.route_id
    # 状态没有迁移 → 不复发事件（D-A5-07）。
    assert events == []


# ------------------------------------------------------------------ §9.2 封锁
def test_blockade_needs_an_adjacent_garrison_and_lifts_on_withdrawal() -> None:
    _fresh()
    world = _world_on("t-block")
    _install(TRADE_ON)
    _prep(world)
    a, b, _ = _open_route(world)
    route_id = world.trade_routes[0].route_id
    path = list(world.trade_routes[0].path_cell_keys)
    cands = _blockade_candidates(world, path, {a, b})
    assert cands
    x = sorted(cands)[0]
    _war(world, a, x, wid="w-x")

    apply_trade_turn(world, 2)
    assert world.trade_routes[0].status is RouteStatus.OPEN
    world.hex_grid[cands[x]].garrison = 5
    apply_trade_turn(world, 3)
    assert world.trade_routes[0].status is RouteStatus.OPEN

    command_events, _ = _blockade_command(world, x, route_id, 3)
    assert [event.type for event in command_events] == ["military.blockade_applied"]
    assert list(world.blockades) == [f"{route_id}|{x}"]
    events = apply_trade_turn(world, 4)
    assert world.trade_routes[0].status is RouteStatus.BLOCKADED
    assert world.trade_routes[0].blocked_by == [x]
    assert [event.type for event in events] == [trade.ROUTE_BLOCKADED_EVENT_TYPE]
    assert world.blockades == {}

    # 邻接驻军还在但无 T=4 续命命令，T=5 自动恢复。
    apply_trade_turn(world, 5)
    assert world.trade_routes[0].status is RouteStatus.OPEN
    assert world.trade_routes[0].blocked_by == []

def test_every_blockader_is_recorded_under_its_own_composite_key() -> None:
    """D-216：两个真实命令各有一个 ``route_id|country`` 标记。"""
    _fresh()
    world = _world_on("t-multi")
    _install(TRADE_ON)
    _prep(world)
    a, b, _ = _open_route(world)
    route_id = world.trade_routes[0].route_id
    path = list(world.trade_routes[0].path_cell_keys)
    cands = _blockade_candidates(world, path, {a, b})
    if len(cands) < 2:
        pytest.skip("这张图上与该路径相邻的第三国不足两个")
    x, y = sorted(cands)[:2]
    _war(world, a, x, wid="w-x")
    _war(world, a, y, wid="w-y")
    world.hex_grid[cands[x]].garrison = 3
    world.hex_grid[cands[y]].garrison = 3
    _blockade_command(world, x, route_id, 1)
    _blockade_command(world, y, route_id, 1)
    assert sorted(world.blockades) == sorted([f"{route_id}|{x}", f"{route_id}|{y}"])
    apply_trade_turn(world, 2)
    assert world.trade_routes[0].status is RouteStatus.BLOCKADED
    assert world.trade_routes[0].blocked_by == sorted([x, y])
    world.hex_grid[cands[x]].garrison = 0
    _blockade_command(world, y, route_id, 2)
    apply_trade_turn(world, 3)
    assert world.trade_routes[0].status is RouteStatus.BLOCKADED
    assert world.trade_routes[0].blocked_by == [y]

def test_both_partners_each_get_a_full_share() -> None:
    """「双方各得一份，不做单边分成」。"""
    _fresh()
    world = _world_on("t-income")
    _install(TRADE_ON)
    _prep(world)
    a, b, _ = _open_route(world)
    assert trade.country_route_income(world, a, 1) == (100.0, 1)
    assert trade.country_route_income(world, b, 1) == (100.0, 1)
    outsider = sorted(k for k in world.countries if k not in (a, b))[0]
    assert trade.country_route_income(world, outsider, 1) == (0.0, 0)


def test_blockaded_income_uses_the_slot_while_open_uses_the_base() -> None:
    _fresh()
    world = _world_on("t-slot")
    _install(TRADE_ON)
    _prep(world)
    a, b, _ = _open_route(world)
    route_id = world.trade_routes[0].route_id
    path = list(world.trade_routes[0].path_cell_keys)
    cands = _blockade_candidates(world, path, {a, b})
    assert cands
    x = sorted(cands)[0]
    _war(world, a, x, wid="w-x")
    world.hex_grid[cands[x]].garrison = 4
    _blockade_command(world, x, route_id, 1)
    apply_trade_turn(world, 2)
    assert world.trade_routes[0].status is RouteStatus.BLOCKADED
    assert trade.country_route_income(world, a, 2) == (25.0, 1)

def test_length_factor_is_clamped_at_zero() -> None:
    """负旋钮配长路会把因子推成负数，而负收入是「做生意倒赔钱」——另一套语义。"""
    spec = _install(
        {
            "base_route_value": 100.0,
            "length_factor_per_step": -0.1,
            "blockaded_income_factor": 0.25,
        }
    ).trade
    assert trade.route_length_factor(spec, ["0,0"]) == pytest.approx(1.0)
    assert trade.route_length_factor(spec, ["0,0", "1,0", "2,0"]) == pytest.approx(0.8)
    assert trade.route_length_factor(spec, [f"{i},0" for i in range(40)]) == 0.0


# ------------------------------------------------------------------ 封锁目标投影
def test_blockade_target_projection_requires_war_and_adjacent_garrison() -> None:
    _fresh()
    world = _world_on("t-target")
    _install(TRADE_ON)
    _prep(world)
    a, b, _ = _open_route(world)
    route = world.trade_routes[0]
    path = list(route.path_cell_keys)
    cands = _blockade_candidates(world, path, {a, b})
    assert cands
    outsider = sorted(cands)[0]
    _war(world, a, outsider, wid="w-target")
    world.hex_grid[cands[outsider]].garrison = 7
    targets, truncated = civ.country_blockade_targets(world, outsider, 5)
    assert truncated == 0
    assert [target.route_id for target in targets] == [route.route_id]
    assert targets[0].nearest_cell_key == civ.adjacent_blockade_cell(world, outsider, path)
    assert targets[0].status is route.status

def test_blockade_target_without_war_or_adjacent_troops_is_absent() -> None:
    _fresh()
    world = _world_on("t-target-none")
    _install(TRADE_ON)
    _prep(world)
    a, b, _ = _open_route(world)
    route = world.trade_routes[0]
    cands = _blockade_candidates(world, list(route.path_cell_keys), {a, b})
    assert cands
    outsider = sorted(cands)[0]
    assert civ.country_blockade_targets(world, outsider, 5) == ([], 0)
    _war(world, a, outsider, wid="w-target-none")
    assert civ.country_blockade_targets(world, outsider, 5) == ([], 0)
