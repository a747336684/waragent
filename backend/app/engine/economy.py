"""UPKEEP 阶段经济结算（施工文档 11.10 固定 6 步）。

契约：
- 不得硬编码任何经济常量（施工文档 11.9）；均从 world.economy_constants 读取。
- 不得改 owner_country_id；不得处理战斗 / 外交 / 动员。
- 每国每步写 1 条事件，numeric_impact 含该步的入参与出参。
- 饱和：归一化字段 clamp 到 [0.0, 1.0]；treasury/food_stock/兵力 不得为负。
- 确定性：按 country_id 字典序递交国家，保证多次运行同入同出。
"""
from __future__ import annotations

import math

from app.domain.enums import EventDomain, TreatyType, TurnPhase
from app.domain.events import DomainEvent, EventVisibility
from app.domain.models import Country, Region
from app.domain.world import WorldState


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _region_yield(region: Region, country_id: str, occupied_yield: float) -> float:
    """施工文档 11.10 步 1：只统计 controller==country_id 的地区；
    owner==controller 取 1.00，否则取 occupied_yield（0.35）。"""
    if region.controller_country_id != country_id:
        return 0.0
    return 1.0 if region.owner_country_id == country_id else occupied_yield


def _apply_front_morale_penalty(world: WorldState, country_id: str, penalty: float) -> None:
    """施工文档 11.10：粮食/财政赤字惩罚作用于「全国前线 morale」。

    前线级 morale 自 Step 7 起存在于 `Front.morale_by_country`；此处逐前线扣减并 clamp。
    """
    if penalty <= 0:
        return
    for front in world.fronts.values():
        if country_id in front.morale_by_country:
            front.morale_by_country[country_id] = _clamp01(
                front.morale_by_country[country_id] - penalty
            )


def _mk_event(
    sim_id: str,
    turn: int,
    seq: int,
    country_id: str,
    event_type: str,
    description: str,
    numeric_impact: dict,
) -> DomainEvent:
    return DomainEvent(
        simulation_id=sim_id,
        turn=turn,
        sequence=seq,
        phase=TurnPhase.UPKEEP,
        domain=EventDomain.ECONOMY,
        type=event_type,
        actor_country_ids=[country_id],
        subject_ids=[country_id],
        description=description,
        numeric_impact=numeric_impact,
        # UPKEEP 本国财政/簮食为 public；本阶段无机密事件
        visibility=EventVisibility.public(),
    )


def _supplied_shortfall(world: WorldState, turn: int, country_id: str) -> float | None:
    """取人口层存好的缺口比例。规则包关闭时直接 ``None``，不碰人口层。

    函数内延迟 import：``population.py`` 要 import 本模块的 ``food_need_of()``，
    模块级导入会成环。
    """
    if not (getattr(world, "ruleset_id", "") or ""):
        return None
    from app.engine.population import stored_shortfall

    return stored_shortfall(world, turn, country_id)


def _resisting_regions(prior_events, turn: int, cid: str) -> set[str]:
    """§11.17：上一回合发生抵抗的占领区，本回合有效产出系数置 0.00。

    抵抗在 AFTERMATH 判定，而产出在 UPKEEP 结算，故与 §11.12 RAID_SUPPLY、
    §11.16 domestic.strike 采用同一种事件回读机制（不新增字段、不新增表）。
    """
    out: set[str] = set()
    for e in prior_events or ():
        if e.type != "war.resistance" or e.turn != turn - 1:
            continue
        ni = e.numeric_impact or {}
        if ni.get("occupier") != cid:
            continue
        rid = ni.get("region_id")
        if isinstance(rid, str):
            out.add(rid)
    return out


def _front_supply_profile(
    world: WorldState, country_id: str, ec
) -> tuple[int, int, float]:
    """返回（前线兵力, 本国侧前线格数, 后勤开销倍率）。

    v1.23 收尾（修复项 3）：§34.1 的症结是「攻城略地不如在家攒钱」。
    前线兵力不仅要吃额外的金币与粮食，还要随战线长度递增：
    战线拉得越开，后勤越贵，这才能给无限扩张装上刹车。

    注意：本函数刻意不导入 hexwar——hexwar.py 已经从本模块导入
    ``_apply_front_morale_penalty``，反向导入会成环。因此前线格数直接读
    ``Front.border_cells_*``；非格层场景（该字段为空）则回退到边境区数量。
    """
    front_troops = 0
    front_cells = 0
    for front in world.fronts.values():
        deployed = front.deployment_by_country.get(country_id, 0)
        if deployed <= 0:
            continue
        front_troops += deployed
        if country_id in front.side_a_countries:
            cells, regions = front.border_cells_a, front.border_regions_a
        else:
            cells, regions = front.border_cells_b, front.border_regions_b
        front_cells += len(cells) if cells else len(regions)

    overhead = min(
        ec.front_supply_overhead_max,
        1.0 + ec.front_supply_length_overhead * front_cells,
    )
    return front_troops, front_cells, overhead


def food_income_of(world: WorldState, country_id: str) -> int:
    """本国本回合的粮收入。与步 4 同一表达式（不含抵抗折损，见 D-139）。"""
    controlled = [
        r for r in world.regions.values() if r.controller_country_id == country_id
    ]
    civ_on = bool(getattr(world, "ruleset_id", "") or "")
    ec = world.economy_constants
    return int(
        sum(
            r.food_output
            * (1.0 if civ_on else _region_yield(r, country_id, ec.occupied_yield))
            for r in controlled
        )
    )


def _front_supply_food(front_troops: int, front_overhead: float, ec) -> int:
    """前线补给粮。抽成函数是因为 ``economy.food`` 事件载荷里也要报这个数，
    而载荷一个字不能改；两处各写一遍 ceil 表达式早晨会跑偏。
    """
    return math.ceil(front_troops * front_overhead * ec.front_supply_food_per_troop)


def food_supply_of(world: WorldState, country_id: str) -> int:
    """可用粮 = 存量 + 本回合粮收入（契约 §5.6「含存量」）。

    [D-139] 为何这个小函数必须住在这里：文档 A §7.2 要求满足系数**含存量**，
    而 §7.3 同时要求 ``population.py`` 里 grep 不到 ``food_stock``（防双花的反向扫描）。
    两条都要满足，就只能把「读存量」也封在粮的主人这一侧；人口层只问「可用粮
    多少」，拿不到也碰不到粮仓本身。
    """
    return world.countries[country_id].food_stock + food_income_of(world, country_id)


def food_need_of(world: WorldState, country_id: str, ec, yield_map=None) -> int:
    """口粮需求：人口口粮 + 军队口粮 + 前线补给。

    [D-139] 这是全库**唯一**一份口粮需求表达式（文档 A §7.2「一个字不改」）。
    ``population.py`` 算满足系数也调它：两处各写一份必然逐渐跑偏，而那种偏差
    会让「饥荒强度」与「粮仓贤负」悸悹对不上，且两侧测试都会是绿的。
    """
    country = world.countries[country_id]
    controlled = [
        r for r in world.regions.values() if r.controller_country_id == country_id
    ]
    if yield_map is None:
        yield_map = {r.id: 1.0 for r in controlled}
    front_troops, _front_cells, front_overhead = _front_supply_profile(
        world, country_id, ec
    )
    troops_total = country.manpower_mobilized + front_troops
    population_effective = sum(r.population * yield_map[r.id] for r in controlled)
    # 前线部队在常规口粮之外再吃一份补给粮，且随战线拉长而变贵。
    return (
        math.ceil(population_effective * ec.food_per_pop)
        + math.ceil(troops_total * ec.food_per_troop)
        + _front_supply_food(front_troops, front_overhead, ec)
    )


def apply_upkeep(
    world: WorldState, turn: int, seq_start: int = 0,
    prior_events: list[DomainEvent] | None = None,
) -> tuple[WorldState, list[DomainEvent]]:
    """就地更新 world，返回新世界与本阶段产生的事件列表（sequence 从 seq_start 递增）。

    事件顺序（施工文档 11.10）：按国家 country_id 字典序，每国依次：
        tax_income → trade_income → food(可能 famine) → military_upkeep → (可能 fiscal_crisis)
    此顺序不得改变（验收要求）。
    """
    ec = world.economy_constants
    events: list[DomainEvent] = []
    seq = seq_start
    sim_id = world.simulation.id
    country_ids = sorted(world.countries.keys())

    for cid in country_ids:
        country: Country = world.countries[cid]
        controlled = [r for r in world.regions.values() if r.controller_country_id == cid]
        resisting = _resisting_regions(prior_events, turn, cid)
        # [D-133] 规则包开启时占领折损已作为格产出的 base，这里不再乘一次。
        civ_on = bool(getattr(world, "ruleset_id", "") or "")
        yield_map = {
            r.id: (0.0 if r.id in resisting
                   else (1.0 if civ_on else _region_yield(r, cid, ec.occupied_yield)))
            for r in controlled
        }

        # ---- 步 2：税收
        base = sum(r.industrial_output * yield_map[r.id] for r in controlled)
        tax_multiplier = (
            (1 - ec.tax_industry_weight + ec.tax_industry_weight * country.industry)
            * (1 - ec.tax_stability_weight + ec.tax_stability_weight * country.stability)
            * (1 - ec.tax_exhaustion_penalty * country.war_exhaustion)
        )
        tax_income = int(round(base * tax_multiplier))
        # §11.16：上一回合 domestic.strike 事件使本回合 tax_income × 0.90（仅一次）
        if prior_events:
            for _pe in prior_events:
                if (_pe.type == "domestic.strike" and _pe.turn == turn - 1
                        and cid in _pe.actor_country_ids):
                    tax_income = int(round(tax_income * 0.90))
                    break
        # v1.20 第二步：战时经济刹车。运行日志显示交战国仍能每回合稳定
        # 增收，经济项占终局得分 71.9%~100%，「打仗」在计分上完全不划算。
        # 开战期间按 wartime_tax_penalty 折扣税收，让战争有真实经济代价。
        if world.active_war_enemies(cid):
            tax_income = int(round(tax_income * (1.0 - ec.wartime_tax_penalty)))
        events.append(
            _mk_event(
                sim_id, turn, seq, cid,
                event_type="economy.tax_income",
                description=f"{country.name} tax income = {tax_income}",
                numeric_impact={
                    "base": base,
                    "industry": country.industry,
                    "stability": country.stability,
                    "war_exhaustion": country.war_exhaustion,
                    "tax_income": tax_income,
                },
            )
        )
        seq += 1

        # ---- 步 3：贸易加成（ACTIVE TRADE，排除与本国处于 ACTIVE 战争的对手）
        # Step 3 未发生战争，实际不会剔除；预先实现隔离以保证契约完整。
        enemy_ids: set[str] = set()
        from app.domain.enums import WarStatus

        for war in world.wars.values():
            if war.status is not WarStatus.ACTIVE:
                continue
            sides_with_me = None
            if cid in war.attackers:
                sides_with_me = set(war.defenders)
            elif cid in war.defenders:
                sides_with_me = set(war.attackers)
            if sides_with_me:
                enemy_ids |= sides_with_me
        trade_partner_count = 0
        for ag in world.agreements.values():
            if ag.type is not TreatyType.TRADE or not ag.active:
                continue
            if cid not in ag.parties:
                continue
            counterparties = [p for p in ag.parties if p != cid]
            if any(p in enemy_ids for p in counterparties):
                continue
            trade_partner_count += 1
        n = min(trade_partner_count, ec.trade_bonus_max_treaties)
        trade_income = int(round(tax_income * ec.trade_bonus_rate * n))
        # [D-A5-04] 贸易旋钮标定齐全时，条约计数式加成让位给路线收入（§9.3）；
        # 库房仍旧只有本文件一个写入点，``trade.py`` 只算不入库。
        # ``ruleset_id == ""`` 或旋钮尚为 ``~`` 时，下面这段整个不执行，旧路径逐字未变。
        from app.engine.trade import country_route_income, trade_layer_ready

        route_income_total = 0.0
        route_count = 0
        if trade_layer_ready(world):
            route_income_total, route_count = country_route_income(world, cid, turn)
            trade_income = int(round(route_income_total))
        trade_impact = {
            "tax_income": tax_income,
            "treaty_count": trade_partner_count,
            "counted": n,
            "trade_income": trade_income,
        }
        trade_desc = f"{country.name} trade income = {trade_income} ({n} treaties)"
        if route_count:
            trade_impact["route_count"] = float(route_count)
            trade_impact["route_income"] = float(route_income_total)
            trade_desc = (
                f"{country.name} trade income = {trade_income} ({route_count} routes)"
            )
        events.append(
            _mk_event(
                sim_id, turn, seq, cid,
                event_type="economy.trade_income",
                description=trade_desc,
                numeric_impact=trade_impact,
            )
        )
        seq += 1

        # ---- 步 4：簮食（收入 vs 需求，短缺→famine）
        food_income = int(sum(r.food_output * yield_map[r.id] for r in controlled))
        # v1.23 收尾（修复项 3）：前线规模与后勤加成先算好，粮食（步 4）与
        # 国库（步 5）两边共用同一套口径，避免两处各算一遍而逐渐跑偏。
        front_troops, front_cells, front_overhead = _front_supply_profile(world, cid, ec)
        # [D-139] 口粮需求只有一份表达式，见 ``food_need_of()``。
        # ``front_supply_food`` 仍要单独算一份：它进 ``economy.food`` 的事件载荷，
        # 而那个载荷属于 v1 字节级回归面，一个字不能改。
        front_supply_food = _front_supply_food(front_troops, front_overhead, ec)
        food_need = food_need_of(world, cid, ec, yield_map)
        new_food_stock = country.food_stock + food_income - food_need
        # [D-139] 规则包开启时，缺口比例由人口层在 UPKEEP ② 一处算出，这里只消费，
        # 使「人口损失 / unrest / stability / morale」四项同源。查不到（规则包关闭，
        # 或本世界未跑人口钩子——比如阶段 B 的决策副本）则回退到 v1 自行重算。
        shortfall_ratio = _supplied_shortfall(world, turn, cid)
        if shortfall_ratio is None:
            shortfall_ratio = (
                min(1.0, -new_food_stock / max(1, food_need))
                if new_food_stock < 0
                else 0.0
            )
        if new_food_stock < 0:
            new_food_stock = 0
        if shortfall_ratio > 0:
            country.stability = _clamp01(country.stability - 0.10 * shortfall_ratio)
            # 11.10 步 4：全国前线 morale -= 0.05 × shortfall_ratio（国家基线同步下调）
            country.morale = _clamp01(country.morale - 0.05 * shortfall_ratio)
            _apply_front_morale_penalty(world, cid, 0.05 * shortfall_ratio)
        country.food_stock = max(0, new_food_stock)
        events.append(
            _mk_event(
                sim_id, turn, seq, cid,
                event_type="economy.food",
                description=(
                    f"{country.name} food: +{food_income} / -{food_need} → stock {country.food_stock}"
                ),
                numeric_impact={
                    "food_income": food_income,
                    "food_need": food_need,
                    "food_stock": country.food_stock,
                    "shortfall_ratio": shortfall_ratio,
                },
            )
        )
        seq += 1
        if shortfall_ratio > 0:
            events.append(
                _mk_event(
                    sim_id, turn, seq, cid,
                    event_type="economy.famine",
                    description=f"{country.name} suffered famine (shortfall {shortfall_ratio:.2f})",
                    numeric_impact={
                        "shortfall_ratio": shortfall_ratio,
                        "stability_after": country.stability,
                        "morale_after": country.morale,
                    },
                )
            )
            seq += 1

        # ---- 步 5：军费与补给支出
        # v1.23 收尾：front_troops / front_overhead 已在步 4 之前算好，此处直接复用。
        # v1.20 第二步：mobilized 已含前线部署，前线只再收取「超出平时的
        # 那一部分」额外军费，而不是在总盘子之外再整段计一次。
        upkeep_units = (
            country.manpower_mobilized
            + front_troops * max(0.0, ec.upkeep_front_multiplier - 1.0)
        )
        military_upkeep = int(
            round(
                upkeep_units
                * ec.upkeep_per_troop
                * (0.80 + 0.40 * country.military_quality)
            )
        )
        # Country.treasury 约束 ge=0 且 validate_assignment=True，因此赤字必須先在本地
        # 变量中计算，再在步 6 按 deficit_ratio 处理后 clamp 写回（直接赋负值
        # 会抛 ValidationError，使整回合事务回滚，且 11.10 步 6 永远不可达）。
        # v1.23 收尾（修复项 3）：前线补给的金币支出。与 military_upkeep 分开记，
        # 因为两者语义不同：前者是「养这些兵」，后者是「把物资送到前线去」，
        # 只有后者会随战线长度递增。
        front_supply_gold = int(
            round(front_troops * front_overhead * ec.front_supply_gold_per_troop)
        )
        raw_treasury = (
            country.treasury + tax_income + trade_income
            - military_upkeep - front_supply_gold
        )
        country.treasury = max(0, raw_treasury)
        country.income_per_turn = (
            tax_income + trade_income - military_upkeep - front_supply_gold
        )
        events.append(
            _mk_event(
                sim_id, turn, seq, cid,
                event_type="economy.military_upkeep",
                description=(
                    f"{country.name} military upkeep = {military_upkeep}; "
                    f"treasury → {raw_treasury}"
                ),
                numeric_impact={
                    "mobilized": country.manpower_mobilized,
                    "front_troops": front_troops,
                    "front_cells": front_cells,
                    "front_supply_overhead": round(front_overhead, 4),
                    "front_supply_gold": front_supply_gold,
                    "front_supply_food": front_supply_food,
                    "military_quality": country.military_quality,
                    "military_upkeep": military_upkeep,
                    "treasury_after": raw_treasury,
                    "income_per_turn": country.income_per_turn,
                },
            )
        )
        seq += 1

        # ---- 步 6：财政赤字处理
        if raw_treasury < 0:
            deficit_ratio = min(1.0, -raw_treasury / max(1, military_upkeep))
            country.treasury = 0
            country.morale = _clamp01(country.morale - 0.05 * deficit_ratio)
            _apply_front_morale_penalty(world, cid, 0.05 * deficit_ratio)
            country.stability = _clamp01(country.stability - 0.05 * deficit_ratio)
            # 11.10 步 6：本回合全国前线 supply 上限 × (1 - 0.30 × deficit_ratio)。
            # 由 CombatEngine 在同回合回读 economy.fiscal_crisis 事件的 deficit_ratio 生效
            # （不新增字段、不新增表，见 11.12 的同类回读约定）。
            events.append(
                _mk_event(
                    sim_id, turn, seq, cid,
                    event_type="economy.fiscal_crisis",
                    description=(
                        f"{country.name} fiscal crisis (deficit ratio {deficit_ratio:.2f})"
                    ),
                    numeric_impact={
                        "deficit_ratio": deficit_ratio,
                        "treasury_after": 0,
                        "stability_after": country.stability,
                        "morale_after": country.morale,
                    },
                )
            )
            seq += 1

    return world, events
