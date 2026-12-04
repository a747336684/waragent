"""MOBILIZATION 阶段（施工文档 §5 步骤 7 / §11.11 / §11.12）。

子顺序（不得改变）：
  0. 前线自动生成（ACTIVE War 中敌对控制区相邻则归一个前线）
  1. pool_snapshot = manpower_mobilized（回合开头值）
  2. 处理所有 REINFORCE_FRONT（只能从 pool_snapshot 取兵）
  3. 处理所有 MOBILIZE（新兵本回合不可用）
  4. 处理 FORTIFY / RECON / RAID_SUPPLY
引擎不含硬编码数值，均读自 world.military_constants。
"""
from __future__ import annotations

import math
import uuid
from typing import Iterable, Mapping

from app.domain.commands import TurnCommandSet
from app.domain.court import DeviationKind
from app.domain.execution import ExecutionContext
from app.domain.enums import (
    EventDomain, EventVisibility as _V, MilitaryAction, TurnPhase, WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.modifiers import (
    ModifierKind, ModifierScope, resolve_for_world, turn_modifiers,
)
from app.domain.models import Front
from app.domain.world import WorldState

def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _is_own_border_region(world: WorldState, country_id: str, region_id) -> bool:
    """本国控制、且与他国控制区接壤的地区（和平期前沿，§8.2 修订）。"""
    if not region_id:
        return False
    reg = world.regions.get(region_id)
    if reg is None or reg.controller_country_id != country_id:
        return False
    for nb_id in reg.neighbors:
        nb = world.regions.get(nb_id)
        if nb and nb.controller_country_id is not None and nb.controller_country_id != country_id:
            return True
    return False


def _seed_front_from_garrison(world: WorldState, front, border_regions, side_countries) -> int:
    """§8.2 修订：开战建立前线时，把边境地区的前沿驻军并入前线部署，并清零驻军。返回并入总兵力。"""
    total = 0
    for rid in border_regions:
        reg = world.regions.get(rid)
        if reg is None or reg.garrison <= 0:
            continue
        cc = reg.controller_country_id
        if cc not in side_countries:
            continue
        g = reg.garrison
        c = world.countries.get(cc)
        front.deployment_by_country[cc] = front.deployment_by_country.get(cc, 0) + g
        front.supply_by_country.setdefault(cc, 1.0)
        front.entrenchment_by_country.setdefault(cc, 0.0)
        if c is not None:
            front.readiness_by_country.setdefault(cc, c.readiness)
            front.morale_by_country.setdefault(cc, c.morale)
        reg.garrison = 0
        total += g
    return total


def _mk_event(
    world: WorldState, turn: int, seq: int, *, type: str,
    actor: list[str], subject: list[str], desc: str,
    numeric: dict, visibility: EventVisibility,
    domain: EventDomain = EventDomain.WAR,
) -> DomainEvent:
    return DomainEvent(
        simulation_id=world.simulation.id, turn=turn, sequence=seq,
        phase=TurnPhase.MOBILIZATION, domain=domain, type=type,
        actor_country_ids=actor, subject_ids=subject,
        description=desc[:2000], numeric_impact=numeric, visibility=visibility,
    )


# ------------------------------------------------------- 前线自动生成
def _ensure_fronts(world: WorldState, turn: int, seq_start: int) -> list[DomainEvent]:
    events: list[DomainEvent] = []
    seq = seq_start
    for war_id in sorted(world.wars.keys()):
        war = world.wars[war_id]
        if war.status is not WarStatus.ACTIVE:
            continue
        side_a = set(war.attackers)
        side_b = set(war.defenders)
        border_a: set[str] = set()
        border_b: set[str] = set()
        for r in world.regions.values():
            if r.controller_country_id in side_a:
                for nb_id in r.neighbors:
                    nb = world.regions.get(nb_id)
                    if nb and nb.controller_country_id in side_b:
                        border_a.add(r.id)
                        border_b.add(nb.id)
        front_id = f"front_{war_id}"
        if not border_a or not border_b:
            if front_id in world.fronts:
                del world.fronts[front_id]
                if front_id in war.front_ids:
                    war.front_ids.remove(front_id)
                events.append(_mk_event(
                    world, turn, seq, type="war.front_dissolved",
                    actor=sorted(side_a | side_b), subject=[war_id],
                    desc=f"战争 {war_id} 无接壤前线，前线解散",
                    numeric={"war_id": war_id},
                    visibility=EventVisibility.public(),
                ))
                seq += 1
            continue
        if front_id in world.fronts:
            f = world.fronts[front_id]
            f.border_regions_a = sorted(border_a)
            f.border_regions_b = sorted(border_b)
            f.side_a_countries = sorted(side_a)
            f.side_b_countries = sorted(side_b)
        else:
            f = Front(
                id=front_id, war_id=war_id,
                side_a_countries=sorted(side_a),
                side_b_countries=sorted(side_b),
                border_regions_a=sorted(border_a),
                border_regions_b=sorted(border_b),
            )
            world.fronts[front_id] = f
            if front_id not in war.front_ids:
                war.front_ids.append(front_id)
            # §8.2 修订：将预先部署在边境地区的前沿驻军并入新前线部署。
            seeded_a = _seed_front_from_garrison(world, f, f.border_regions_a, side_a)
            seeded_b = _seed_front_from_garrison(world, f, f.border_regions_b, side_b)
            events.append(_mk_event(
                world, turn, seq, type="war.front_created",
                actor=sorted(side_a | side_b), subject=[front_id],
                desc=f"前线 {front_id} 开启（战争 {war_id}）",
                numeric={"war_id": war_id, "front_id": front_id,
                         "regions_a": len(border_a), "regions_b": len(border_b),
                         "garrison_seeded_a": seeded_a, "garrison_seeded_b": seeded_b},
                visibility=EventVisibility.public(),
            ))
            seq += 1
    return events


# ------------------------------------------------------- 和平期边境前沿部署
def _apply_border_deploy(world, turn, seq, events, mc, c, cid, target, pool_snapshot, mil) -> int:
    """§8.2 修订：把已动员兵力前沿部署到边境地区（存入 region.garrison）。
    计量 / 费用 / 部分成功逻辑与 REINFORCE_FRONT 一致。返回更新后的 seq。"""
    region = world.regions[target]
    transport_cap = int(math.floor(c.logistics_capacity * mc.logistics_troop_unit))
    infra = region.infrastructure
    max_transfer = int(math.floor(transport_cap * (0.70 + 0.30 * infra)))
    commitment = mil.commitment if mil.commitment is not None else 1.0
    commitment = max(0.10, min(1.00, float(commitment)))
    wanted = int(math.ceil(pool_snapshot[cid] * commitment))
    transfer_intended = min(wanted, max_transfer, pool_snapshot[cid])
    if transfer_intended <= 0:
        events.append(_mk_event(world, turn, seq, type="mobilization.failed",
            actor=[cid], subject=[target],
            desc="无可转移兵力或运输上限为零",
            numeric={"reason": "zero_capacity", "transport_cap": transport_cap,
                     "max_transfer": max_transfer, "pool_snapshot": pool_snapshot[cid]},
            visibility=EventVisibility.public()))
        return seq + 1
    cost_intended = round(transfer_intended * mc.move_cost_per_troop)
    partial = False
    if cost_intended > c.treasury:
        if mc.move_cost_per_troop > 0:
            affordable = int(math.floor(c.treasury / mc.move_cost_per_troop))
        else:
            affordable = transfer_intended
        transfer = min(transfer_intended, affordable)
        partial = transfer < transfer_intended
    else:
        transfer = transfer_intended
    if transfer <= 0:
        events.append(_mk_event(world, turn, seq, type="mobilization.failed",
            actor=[cid], subject=[target],
            desc="财政不足以运输任何兵力",
            numeric={"reason": "insufficient_funds", "treasury": c.treasury,
                     "needed": cost_intended},
            visibility=EventVisibility.public()))
        return seq + 1
    cost_actual = round(transfer * mc.move_cost_per_troop)
    c.treasury = max(0, c.treasury - cost_actual)
    # v1.20 第二步：不再扣减 manpower_mobilized。前沿部署是同一批兵的
    # 空间再分布，不是消耗；扣减会与 hex_garrison_projection 的守恒口径
    # （mobilized 已含 region.garrison）重复计算，使兵力凭空蒸发。
    region.garrison = region.garrison + transfer
    etype = "mobilization.partial" if partial else "mobilization.border_deployed"
    events.append(_mk_event(world, turn, seq, type=etype,
        actor=[cid], subject=[target],
        desc=f"{cid} 向边境地区 {target} 前沿部署 {transfer} 兵 → 驻军 {region.garrison}",
        numeric={"region_id": target, "transfer": transfer,
                 "transfer_intended": transfer_intended,
                 "transport_cap": transport_cap, "max_transfer": max_transfer,
                 "cost": cost_actual, "garrison_after": region.garrison,
                 "partial": bool(partial)},
        visibility=EventVisibility.public()))
    return seq + 1


# ------------------------------------------------------- MOBILIZATION 主入口

def _mobilize_budget(
    execution_context: "Mapping[str, ExecutionContext] | None",
    country_id: str,
    treasury: int,
) -> float:
    """本回合 MOBILIZE 可动用的金钱上限（施工文档 §9.3 / §9.4）。

    仅当该国确实发生了已生效的 ``FINANCE_UNDERFUND`` 偏移时，上限才从国库真实
    余额收紧到 ``resource_envelope.gold_allocated``；**未拨的钱仍留在国库**，不蒸发。

    ``execution_context`` 为 ``None``（旧调用方）或本国无该偏移时，返回值恒等于
    ``treasury``，因此 v1.46 行为逐字节不变（§9.4）。

    输入：按国家 id 索引的执行上下文表、国家 id、该国当前国库。
    输出：本回合征召可花费的金钱上限。
    异常：无。
    """
    if not execution_context:
        return treasury
    ctx = execution_context.get(country_id)
    if ctx is None:
        return treasury
    for deviation in ctx.deviations:
        if deviation.applied and deviation.kind is DeviationKind.FINANCE_UNDERFUND:
            return min(float(treasury), ctx.resource_envelope.gold_allocated)
    return treasury


def apply_mobilization(
    world: WorldState,
    turn: int,
    commands_by_country: dict[str, TurnCommandSet],
    *, seq_start: int = 0,
    prior_events: list[DomainEvent] | None = None,
    execution_context: Mapping[str, ExecutionContext] | None = None,
) -> tuple[WorldState, list[DomainEvent]]:
    mc = world.military_constants
    events: list[DomainEvent] = []
    seq = seq_start
    # 11.12：RAID_SUPPLY 若突袭方上一回合在同一前线做过 RECON，则使用
    # raid_supply_factor_with_recon（0.75）而非 raid_supply_factor（0.85）。
    recon_prev: set[tuple[str, str]] = set()  # (front_id, country_id)
    for _pe in prior_events or []:
        if _pe.turn == turn - 1 and _pe.type == "military.recon" and _pe.actor_country_ids:
            _fid = _pe.numeric_impact.get("front_id")
            if _fid:
                recon_prev.add((_fid, _pe.actor_country_ids[0]))

    # Step 0：前线自动生成 / 刷新
    front_events = _ensure_fronts(world, turn, seq)
    events.extend(front_events)
    seq += len(front_events)

    # Step 1：pool_snapshot（回合开头 mobilized）
    pool_snapshot: dict[str, int] = {cid: c.manpower_mobilized for cid, c in world.countries.items()}

    country_ids = sorted(commands_by_country.keys())

    # Step 2：REINFORCE_FRONT（v1.35：每回合最多 3 个主军事动作槽位，逐个处理）
    for cid in country_ids:
        cmd = commands_by_country[cid]
        for mil in cmd.military:
            if mil.action is not MilitaryAction.REINFORCE_FRONT:
                continue
            c = world.countries[cid]
            target = mil.target_id
            # §8.2 修订：目标为本国边境地区时，执行和平期前沿部署（存入 region.garrison）。
            if _is_own_border_region(world, cid, target):
                seq = _apply_border_deploy(
                    world, turn, seq, events, mc, c, cid, target, pool_snapshot, mil)
                continue
            if not target or target not in world.fronts:
                events.append(_mk_event(world, turn, seq, type="mobilization.failed",
                    actor=[cid], subject=[target or ""],
                    desc="REINFORCE_FRONT 目标前线不存在",
                    numeric={"reason": "front_not_found"},
                    visibility=EventVisibility.public()))
                seq += 1
                continue
            front = world.fronts[target]
            if cid not in (front.side_a_countries + front.side_b_countries):
                events.append(_mk_event(world, turn, seq, type="mobilization.failed",
                    actor=[cid], subject=[target],
                    desc="非本前线参战国，不得增援",
                    numeric={"reason": "not_on_front"},
                    visibility=EventVisibility.public()))
                seq += 1
                continue
            transport_cap = int(math.floor(c.logistics_capacity * mc.logistics_troop_unit))
            side_borders = (front.border_regions_a if cid in front.side_a_countries
                            else front.border_regions_b)
            if side_borders:
                infra = sum(world.regions[rid].infrastructure for rid in side_borders) / len(side_borders)
            else:
                infra = 0.0
            max_transfer = int(math.floor(transport_cap * (0.70 + 0.30 * infra)))
            commitment = mil.commitment if mil.commitment is not None else 1.0
            commitment = max(0.10, min(1.00, float(commitment)))
            wanted = int(math.ceil(pool_snapshot[cid] * commitment))
            transfer_intended = min(wanted, max_transfer, pool_snapshot[cid])
            if transfer_intended <= 0:
                events.append(_mk_event(world, turn, seq, type="mobilization.failed",
                    actor=[cid], subject=[target],
                    desc="无可转移兵力或运输上限为零",
                    numeric={"reason": "zero_capacity",
                             "transport_cap": transport_cap, "max_transfer": max_transfer,
                             "pool_snapshot": pool_snapshot[cid]},
                    visibility=EventVisibility.public()))
                seq += 1
                continue
            cost_intended = round(transfer_intended * mc.move_cost_per_troop)
            partial = False
            if cost_intended > c.treasury:
                if mc.move_cost_per_troop > 0:
                    affordable = int(math.floor(c.treasury / mc.move_cost_per_troop))
                else:
                    affordable = transfer_intended
                transfer = min(transfer_intended, affordable)
                partial = transfer < transfer_intended
            else:
                transfer = transfer_intended
            if transfer <= 0:
                events.append(_mk_event(world, turn, seq, type="mobilization.failed",
                    actor=[cid], subject=[target],
                    desc="财政不足以运输任何兵力",
                    numeric={"reason": "insufficient_funds",
                             "treasury": c.treasury,
                             "needed": cost_intended},
                    visibility=EventVisibility.public()))
                seq += 1
                continue
            cost_actual = round(transfer * mc.move_cost_per_troop)
            c.treasury = max(0, c.treasury - cost_actual)
            # v1.20 第二步：同上，增援前线是再分布而非消耗，不扣 mobilized。
            # 修复前每次 REINFORCE_FRONT 都会让本国投影总兵力等额减少，
            # 表现为「越增援前线越弱」，且动员池很快归零。
            prior_troops = front.deployment_by_country.get(cid, 0)
            prior_readiness = front.readiness_by_country.get(cid, c.readiness)
            prior_morale = front.morale_by_country.get(cid, c.morale)
            new_total = prior_troops + transfer
            front.deployment_by_country[cid] = new_total
            front.readiness_by_country[cid] = _clamp01(
                (prior_readiness * prior_troops + c.readiness * transfer) / new_total)
            front.morale_by_country[cid] = _clamp01(
                (prior_morale * prior_troops + c.morale * transfer) / new_total)
            front.supply_by_country.setdefault(cid, 1.0)
            front.entrenchment_by_country.setdefault(cid, 0.0)
            etype = "mobilization.partial" if partial else "mobilization.reinforced"
            events.append(_mk_event(world, turn, seq, type=etype,
                actor=[cid], subject=[target],
                desc=f"{cid} 向 {target} 增援 {transfer} 兵 → 部署 {new_total}",
                numeric={"front_id": target, "transfer": transfer,
                         "transfer_intended": transfer_intended,
                         "transport_cap": transport_cap, "max_transfer": max_transfer,
                         "cost": cost_actual, "deployment_after": new_total,
                         "partial": bool(partial)},
                visibility=EventVisibility.public()))
            seq += 1

    # Step 3：MOBILIZE（v1.35：逐槽位处理）
    for cid in country_ids:
        cmd = commands_by_country[cid]
        for mil in cmd.military:
            if mil.action is not MilitaryAction.MOBILIZE:
                continue
            c = world.countries[cid]
            raw = mil.commitment if mil.commitment is not None else mc.mobilize_ratio_default
            ceiling = float(mc.mobilize_ratio_max)
            ruleset_id = str(getattr(world, "ruleset_id", "") or "")
            if ruleset_id:
                from app.domain.civ import _try_load_ruleset

                ruleset = _try_load_ruleset(ruleset_id)
                if ruleset is not None:
                    ceiling = float(
                        resolve_for_world(
                            world,
                            turn,
                            ceiling,
                            ModifierKind.MOBILIZATION_CEILING,
                            [
                                (ModifierScope.WORLD, ""),
                                (ModifierScope.COUNTRY, cid),
                            ],
                            turn_modifiers(world, turn),
                            ruleset,
                        ).value
                    )
            # G-3 / §2.4：修正只替换 batch_wanted 的既有上限；预算与逐槽位
            # 批次逻辑保持原样。兼容局 ceiling 恰为旧 mobilize_ratio_max。
            ratio = max(mc.mobilize_ratio_min, min(ceiling, float(raw)))
            batch_wanted = int(math.ceil(c.manpower_available * ratio))
            cost_wanted = round(batch_wanted * mc.mobilize_cost_per_troop)
            # v2.0 §9.3/§9.4：财政阳奉阴违只压「本回合实际拨付」，国库余额不动。
            # 无偏移时 budget == c.treasury，下面整段与 v1.46 逐字节等价。
            budget = _mobilize_budget(execution_context, cid, c.treasury)
            partial = False
            if cost_wanted > budget:
                if mc.mobilize_cost_per_troop > 0:
                    batch = int(math.floor(budget / mc.mobilize_cost_per_troop))
                else:
                    batch = batch_wanted
                partial = batch < batch_wanted
            else:
                batch = batch_wanted
            if batch <= 0:
                events.append(_mk_event(world, turn, seq, type="mobilization.failed",
                    actor=[cid], subject=[cid],
                    desc="财政不足，本回合无法征召",
                    numeric={"reason": "insufficient_funds",
                             "treasury": c.treasury, "cost_wanted": cost_wanted,
                             "ratio": ratio, "batch_wanted": batch_wanted},
                    visibility=EventVisibility.public()))
                seq += 1
                continue
            cost_actual = round(batch * mc.mobilize_cost_per_troop)
            c.manpower_available = max(0, c.manpower_available - batch)
            c.manpower_mobilized = c.manpower_mobilized + batch
            c.treasury = max(0, c.treasury - cost_actual)
            c.stability = _clamp01(c.stability - mc.mobilize_stability_cost)
            etype = "mobilization.partial" if partial else "mobilization.mobilized"
            events.append(_mk_event(world, turn, seq, type=etype,
                actor=[cid], subject=[cid],
                desc=f"{cid} 征召 {batch} 兵 → mobilized {c.manpower_mobilized}",
                numeric={"batch": batch, "batch_wanted": batch_wanted,
                         "ratio": ratio, "cost": cost_actual,
                         "treasury_after": c.treasury, "stability_after": c.stability,
                         "mobilized_after": c.manpower_mobilized, "partial": bool(partial)},
                visibility=EventVisibility.public()))
            seq += 1

    # Step 4：FORTIFY / RECON / RAID_SUPPLY（v1.35：逐槽位处理）
    for cid in country_ids:
        cmd = commands_by_country[cid]
        for mil in cmd.military:
            action = mil.action
            c = world.countries[cid]
            target = mil.target_id

            if action is MilitaryAction.FORTIFY:
                region = world.regions.get(target) if target else None
                if not region or region.controller_country_id != cid or region.fortification_level >= 4:
                    events.append(_mk_event(world, turn, seq, type="military.fortify_failed",
                        actor=[cid], subject=[target or ""],
                        desc="目标地区无法继续修建工事",
                        numeric={"reason": "target_not_fortifiable"},
                        visibility=EventVisibility.public()))
                    seq += 1
                    continue
                cost = mc.fortify_cost_base * (region.fortification_level + 1)
                if c.treasury < cost:
                    events.append(_mk_event(world, turn, seq, type="military.fortify_failed",
                        actor=[cid], subject=[target],
                        desc="财政不足以修建工事",
                        numeric={"reason": "insufficient_funds",
                                 "cost": cost, "treasury": c.treasury},
                        visibility=EventVisibility.public()))
                    seq += 1
                    continue
                c.treasury -= cost
                region.fortification_level += 1
                events.append(_mk_event(world, turn, seq, type="military.fortified",
                    actor=[cid], subject=[target],
                    desc=f"{target} 工事升至 {region.fortification_level} 级",
                    numeric={"region_id": target,
                             "fortification_level_after": region.fortification_level,
                             "cost": cost, "treasury_after": c.treasury},
                    visibility=EventVisibility.public()))
                seq += 1

            elif action is MilitaryAction.RECON:
                if target and target in world.fronts:
                    events.append(_mk_event(world, turn, seq, type="military.recon",
                        actor=[cid], subject=[target],
                        desc=f"{cid} 在前线 {target} 实施侦察",
                        numeric={"front_id": target}, domain=EventDomain.INTEL,
                        visibility=EventVisibility.public()))
                    seq += 1
                elif _is_own_border_region(world, cid, target):
                    # §8.2 修订：和平期自边境地区侦察邻国。
                    region = world.regions[target]
                    observed = sorted({
                        world.regions[nb].controller_country_id
                        for nb in region.neighbors
                        if nb in world.regions
                        and world.regions[nb].controller_country_id is not None
                        and world.regions[nb].controller_country_id != cid
                    })
                    events.append(_mk_event(world, turn, seq, type="military.recon",
                        actor=[cid], subject=[target],
                        desc=f"{cid} 自边境地区 {target} 侦察邻国 {', '.join(observed) or '(无)'}",
                        numeric={"region_id": target, "observed_country_ids": observed},
                        domain=EventDomain.INTEL,
                        visibility=EventVisibility.public()))
                    seq += 1

            elif action is MilitaryAction.RAID_SUPPLY:
                if not target or target not in world.fronts:
                    continue
                front = world.fronts[target]
                opposing = (front.side_b_countries if cid in front.side_a_countries
                            else front.side_a_countries)
                # 11.12：上一回合本国在本前线做过 RECON → 突袭效果更强（0.75）
                with_recon = (target, cid) in recon_prev
                for victim in sorted(opposing):
                    events.append(_mk_event(world, turn, seq, type="military.supply_raided",
                        actor=[cid], subject=[victim],
                        desc=f"{cid} 褴扰 {victim} 在前线 {target} 的补给",
                        numeric={"front_id": target, "victim_country_id": victim,
                                 "with_recon": with_recon},
                        visibility=EventVisibility.public()))
                    seq += 1

    return world, events


__all__ = ["apply_mobilization"]
