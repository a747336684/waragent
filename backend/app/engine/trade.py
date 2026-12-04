"""贸易与封锁层：UPKEEP ④ 的实现体（文档 A §九）。**A 独占**。

三问（契约 §八.3）：``trade_routes`` 与 ``blockades`` 的主人是**世界**；写入相只有
UPKEEP ④（本模块）；未登记进 ``CIV_VISIBILITY`` 的字段一律不可见。

本层的三条铁律：

1. **绝不自写第二套连通算法**（§9.1）。通路一律走 ``hexgrid.find_path``，路程也从
   它返回的路径长度上读。自己再写一个 BFS，就会出现「战斗按一套算法推进、商路按
   另一套算法判通」的两本账，而且两套算法只会在极少数地形上分歧——测不出来。
2. **每回合全量重算，不做增量**（§9.3）。条约还在吗、还没打起来吗、路还通吗、
   路上有没有敌军，全部由当前世界状态现推。增量维护会让「部队早已死光、商路
   还断着」这类幽灵状态无声长存。
3. **收入不进库房**。本模块只把收入算出来并暴露给 ``economy.py``；国库仍旧只有
   ``economy.py`` 一个写入点（D-A5-04）。两处都能加钱，对不上账时就无从追责。

数值全在 ``TradeSpec``：三个旋钮任一为空 → 本层全程 no-op（与人口层、建设层同例）。
所以 ``classical`` 包在 A6 填数之前，接上本模块也是零行为变化。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from app.domain.enums import (
    EventDomain,
    FacilityKind,
    RouteStatus,
    TreatyType,
    TurnPhase,
    WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.civ import TradeRoute
    from app.domain.hexgrid import HexCell
    from app.domain.ruleset import Ruleset, TradeSpec
    from app.domain.world import WorldState

ROUTE_OPENED_EVENT_TYPE = "trade.route_opened"
ROUTE_BLOCKADED_EVENT_TYPE = "trade.route_blockaded"
ROUTE_SEVERED_EVENT_TYPE = "trade.route_severed"


def _ruleset_and_spec(world: "WorldState") -> tuple["Ruleset | None", "TradeSpec | None"]:
    from app.domain.civ import _ruleset_id, _try_load_ruleset

    ruleset = _try_load_ruleset(_ruleset_id(world))
    if ruleset is None:
        return (None, None)
    return (ruleset, ruleset.trade)


def trade_layer_ready(world: "WorldState") -> bool:
    """三个旋钮全部标定才开工。``economy.py`` 用它决定是否让位给路线收入。

    只要有一个是 ``~``，收入公式就会静默地少一个因子（或多一个 0），A6 标定时
    很难看出是哪一环没接上。宁可整层不动。
    """
    _, spec = _ruleset_and_spec(world)
    if spec is None:
        return False
    return (
        spec.base_route_value is not None
        and spec.length_factor_per_step is not None
        and spec.blockaded_income_factor is not None
    )


def _ev(
    world: "WorldState",
    turn: int,
    seq: int,
    country_ids: list[str],
    event_type: str,
    description: str,
    impact: dict,
) -> DomainEvent:
    ids = sorted(set(country_ids))
    return DomainEvent(
        simulation_id=world.simulation.id,
        turn=turn,
        sequence=seq,
        phase=TurnPhase.UPKEEP,
        domain=EventDomain.ECONOMY,
        type=event_type,
        actor_country_ids=ids,
        description=description[:2000],
        numeric_impact=impact,
        visibility=(EventVisibility.restricted(ids) if ids else EventVisibility.god()),
    )


def _enemies_of(world: "WorldState", country_id: str) -> set[str]:
    """与本国处于 ACTIVE 战争的对手。

    口径与 ``economy.py`` 的贸易分支逐字一致：只读 ``world.wars``，**不读历史账**
    （§9.1）。历史账里的旧仇会让停战多年的两国永远签不成商路。
    """
    out: set[str] = set()
    for war in world.wars.values():
        if war.status is not WarStatus.ACTIVE:
            continue
        if country_id in war.attackers:
            out |= set(war.defenders)
        elif country_id in war.defenders:
            out |= set(war.attackers)
    return out


def _eligible_pairs(world: "WorldState", turn: int) -> list[tuple[str, str]]:
    """本回合有资格成路的国家对：通商条约生效中，且两国非交战（§9.1 前两条）。

    一个 ``pair_key`` 只出一条路线——多签几份 TRADE 条约不叠加，这正是
    「条约是必要条件，不是加成因子」的落地方式（D-A5-02）。
    """
    from app.domain.civ import pair_key

    enemies: dict[str, set[str]] = {}
    seen: dict[str, tuple[str, str]] = {}
    for ag in world.agreements.values():
        if ag.type is not TreatyType.TRADE or not ag.active:
            continue
        if ag.start_turn > turn:
            continue
        if ag.end_turn is not None and turn > ag.end_turn:
            continue
        parties = [p for p in sorted(set(ag.parties)) if p in world.countries]
        for idx, a in enumerate(parties):
            if a not in enemies:
                enemies[a] = _enemies_of(world, a)
            for b in parties[idx + 1 :]:
                if b in enemies[a]:
                    continue
                key = pair_key(a, b)
                if key not in seen:
                    seen[key] = (min(a, b), max(a, b))
    return [seen[k] for k in sorted(seen)]


def _endpoint_of(world: "WorldState", country_id: str) -> str | None:
    """本国的商路端点：控制的格里 ``MARKET`` 最多的一格，并列取 ``hex_key`` 最小。

    并列取最小不是审美，是**重放稳定**（§9.1）：端点参与 ``derive_route_id``，
    端点一抖，同一条商路在两次重放里就会得到两个 ``route_id``。
    """
    best: tuple[int, str] | None = None
    for key, cell in world.hex_grid.items():
        if cell.controller_country_id != country_id:
            continue
        state = world.cell_state.get(key)
        markets = sum(1 for f in state.facilities if f is FacilityKind.MARKET) if state else 0
        cand = (-markets, key)
        if best is None or cand < best:
            best = cand
    return None if best is None else best[1]


def _hostiles_to(world: "WorldState", a: str, b: str) -> set[str]:
    """对这条商路怀敌意的第三方：与任一端处于 ACTIVE 战争，且不在这对国家之内。"""
    return (_enemies_of(world, a) | _enemies_of(world, b)) - {a, b}


def _path_between(
    world: "WorldState", a: str, b: str, hostiles: set[str]
) -> list[str] | None:
    """两端之间避开敌对第三方控制格的陆路（§9.1 第三条）。"""
    from app.domain.hexgrid import find_path

    start = _endpoint_of(world, a)
    goal = _endpoint_of(world, b)
    if start is None or goal is None:
        return None

    def passable(cell: "HexCell") -> bool:
        return cell.controller_country_id not in hostiles

    return find_path(world.hex_grid, start, goal, passable)


def _command_blockaders(
    world: "WorldState",
    route_id: str,
    pair: str,
    path: list[str],
    marks: list[object],
    turn: int,
) -> list[str]:
    """复核并消费 COMBAT T-1 写下的真实封锁命令（D-216）。

    普通敌军占领/驻扎不在本函数输入里，因此不可能凭驻军自动产生封锁。
    路线、战争或邻接驻军任一条件在 T+1 消失，标记即无效且不会续存。
    """
    from app.domain.civ import adjacent_blockade_cell

    members = set(pair.split("|"))
    blocked_by: set[str] = set()
    for mark in sorted(
        marks,
        key=lambda item: (
            str(getattr(item, "route_id", "")),
            str(getattr(item, "by_country_id", "")),
        ),
    ):
        if int(getattr(mark, "turn", -1)) != int(turn) - 1:
            continue
        if str(getattr(mark, "route_id", "")) != route_id:
            continue
        country_id = str(getattr(mark, "by_country_id", "") or "")
        if not country_id or country_id in members:
            continue
        if not (members & set(world.active_war_enemies(country_id))):
            continue
        if not adjacent_blockade_cell(world, country_id, path):
            continue
        blocked_by.add(country_id)
    return sorted(blocked_by)


def route_length_factor(spec: "TradeSpec", path_cell_keys: list[str]) -> float:
    """``max(0.0, 1.0 + length_factor_per_step × 步数)``，步数 = 路径格数 − 1。

    下限 0 是必须的：负旋钮配长路会把因子推成负数，而负收入等于「做生意倒赔钱」，
    那是另一套语义，不能从这个旋钮偷偷溢出来。
    """
    steps = max(0, len(path_cell_keys) - 1)
    per_step = float(spec.length_factor_per_step or 0.0)
    return max(0.0, 1.0 + per_step * steps)


def _status_factor(spec: "TradeSpec", status: RouteStatus) -> float:
    """[D-A5-03] 只有 ``BLOCKADED`` 读旋钮。``OPEN`` 的 1.0 是基数本身，
    ``SEVERED`` 的 0 更是定义——它当回合就被移出 ``trade_routes``，走不到这里。
    """
    if status is RouteStatus.OPEN:
        return 1.0
    if status is RouteStatus.BLOCKADED:
        return float(spec.blockaded_income_factor or 0.0)
    return 0.0


def route_income(
    world: "WorldState", route: "TradeRoute", country_id: str, turn: int
) -> float:
    """单条路线给 ``country_id`` 带来的收入（§9.3）。

    **双方各得一份，不做单边分成**：所以本函数按 ``country_id`` 各算一次，
    修正栈也各自结算——甲的 ``TRADE_ROUTE_VALUE`` 加成不该白送给乙。
    """
    from app.domain.modifiers import (
    ModifierKind, ModifierScope, resolve_for_world, turn_modifiers,
)

    ruleset, spec = _ruleset_and_spec(world)
    if ruleset is None or spec is None:
        return 0.0
    base = (
        float(route.base_value)
        * route_length_factor(spec, route.path_cell_keys)
        * _status_factor(spec, route.status)
    )
    mods = turn_modifiers(world, turn)
    chain = [(ModifierScope.WORLD, ""), (ModifierScope.COUNTRY, country_id)]
    return float(
        resolve_for_world(
            world, turn, base, ModifierKind.TRADE_ROUTE_VALUE,
            chain, mods, ruleset,
        ).value
    )


def country_route_income(
    world: "WorldState", country_id: str, turn: int
) -> tuple[float, int]:
    """本国本回合的路线收入合计与参与的路线条数。``economy.py`` 的唯一入口。"""
    if not trade_layer_ready(world):
        return (0.0, 0)
    total = 0.0
    count = 0
    for route in getattr(world, "trade_routes", None) or []:
        if country_id not in route.pair_key.split("|"):
            continue
        count += 1
        total += route_income(world, route, country_id, turn)
    return (total, count)


def apply_trade_routes_turn(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list[DomainEvent]:
    """UPKEEP ④：路线复核，并只消费上一回合真实 ``BLOCKADE`` 命令（D-216）。

    收入不在这里落库房，由 ``economy.py`` 在同回合稍后取用（D-A5-04）。
    """
    from app.domain.civ import TradeRoute, derive_route_id, pair_key

    events: list[DomainEvent] = []
    if not trade_layer_ready(world):
        return events
    _, spec = _ruleset_and_spec(world)
    if spec is None or not world.hex_grid:
        return events

    previous = {r.pair_key: r for r in (getattr(world, "trade_routes", None) or [])}
    # 先冻结可消费的 T-1 命令，再清容器；COMBAT T 会在本回合稍后写入下一批。
    command_marks = list((getattr(world, "blockades", None) or {}).values())
    world.blockades.clear()

    routes: list["TradeRoute"] = []
    for a, b in _eligible_pairs(world, turn):
        hostiles = _hostiles_to(world, a, b)
        path = _path_between(world, a, b, hostiles)
        if not path:
            continue
        key = pair_key(a, b)
        route_id = derive_route_id(key, path[0], path[-1])
        blockers = _command_blockaders(
            world, route_id, key, path, command_marks, turn
        )
        routes.append(
            TradeRoute(
                route_id=route_id,
                pair_key=key,
                path_cell_keys=list(path),
                status=RouteStatus.BLOCKADED if blockers else RouteStatus.OPEN,
                base_value=float(spec.base_route_value or 0.0),
                blocked_by=blockers,
            )
        )

    routes.sort(key=lambda r: r.route_id)
    world.trade_routes = routes
    current = {r.pair_key: r for r in routes}
    seq = seq_start

    # [D-A5-07] 事件按**状态迁移**发，不按当前状态每回合复发。状态本身是全量重算的
    # （铁律 2），但一条封了二十回合的商路复读二十条同样的事件，只会把纪要冲垮。
    for key in sorted(current):
        route = current[key]
        members = key.split("|")
        was = previous.get(key)
        if was is None:
            events.append(
                _ev(
                    world, turn, seq, members, ROUTE_OPENED_EVENT_TYPE,
                    f"trade route {key} open across {len(route.path_cell_keys)} cells",
                    {
                        "path_length": float(len(route.path_cell_keys)),
                        "base_value": float(route.base_value),
                    },
                )
            )
            seq += 1
        if route.status is RouteStatus.BLOCKADED and (
            was is None or was.status is not RouteStatus.BLOCKADED
        ):
            events.append(
                _ev(
                    world, turn, seq, members + route.blocked_by,
                    ROUTE_BLOCKADED_EVENT_TYPE,
                    f"trade route {key} blockaded by {', '.join(route.blocked_by)}",
                    {
                        "path_length": float(len(route.path_cell_keys)),
                        "blockader_count": float(len(route.blocked_by)),
                    },
                )
            )
            seq += 1

    for key in sorted(set(previous) - set(current)):
        events.append(
            _ev(
                world, turn, seq, key.split("|"), ROUTE_SEVERED_EVENT_TYPE,
                f"trade route {key} severed: treaty, war or road no longer holds",
                {"path_length": float(len(previous[key].path_cell_keys))},
            )
        )
        seq += 1

    return events
