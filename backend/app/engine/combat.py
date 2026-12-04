"""COMBAT 阶段（施工文档 §5 步骤 7 / 上游 §8.5–8.8 / §11.1–11.4 / §11.12）。

关键约束：
- 多国同攻同一地区合并为 1 个 Battle（§11.3），行动强度 max(PROBE<ASSAULT<BREAKTHROUGH)。
- 前线字典序 → 前线内目标地区字典序；battle_index 从 0 递增，用于子种子。
- 确定性：子种子 = SHA256(sim_seed || turn || front_id || battle_index)[:8]，不依赖 dict 插入顺序。
- 伤亡不超过投入；控制权变更时工事 floor(prev/2)。
- WITHDRAW 在本阶段末尾处理：将本国前线部署退回 mobilized 池，不产生伤亡。
引擎不含硬编码数值（总体上，仅 §8.5–8.8 与 §11.1–11.4 直接列出的表格常量作为引擎不变量内联）。
"""
from __future__ import annotations

import hashlib
import math
import uuid
from typing import Iterable, Mapping

from app.domain.commands import TurnCommandSet
from app.domain.execution import ExecutionContext
from app.domain.enums import (
    BattleOutcome, EventDomain, MilitaryAction,
    RegionControlStatus, Terrain, TreatyType, TurnPhase, WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.models import Battle, BattleInputs
from app.domain.world import WorldState

# ------------------------------------------------------- 上游 §8.6 固定因子
_OPERATION_FACTOR = {
    MilitaryAction.PROBE: 0.80,
    MilitaryAction.ASSAULT: 1.00,
    MilitaryAction.BREAKTHROUGH: 1.18,
}
_ACTION_STRENGTH = {
    MilitaryAction.PROBE: 1,
    MilitaryAction.ASSAULT: 2,
    MilitaryAction.BREAKTHROUGH: 3,
}
_TERRAIN_FACTOR = {
    Terrain.PLAINS: 1.00, Terrain.FOREST: 1.15, Terrain.HILLS: 1.15,
    Terrain.MOUNTAINS: 1.35, Terrain.URBAN: 1.25, Terrain.COASTAL: 1.00,
}
# 上游 8.5 supply operation multiplier
_SUPPLY_OP_MULT = {
    MilitaryAction.HOLD: 0.80, MilitaryAction.PROBE: 1.00,
    MilitaryAction.ASSAULT: 1.25, MilitaryAction.BREAKTHROUGH: 1.60,
    MilitaryAction.WITHDRAW: 0.70,
}
# 上游 8.4 default commitments
_DEFAULT_COMMITMENT = {
    MilitaryAction.PROBE: 0.15,
    MilitaryAction.ASSAULT: 0.30,
    MilitaryAction.BREAKTHROUGH: 0.55,
}
# 上游 8.8 base casualty ranges (base_rate, min_rate, max_rate)
_CASUALTY = {
    MilitaryAction.PROBE: (0.035, 0.020, 0.050),
    MilitaryAction.ASSAULT: (0.085, 0.050, 0.120),
    MilitaryAction.BREAKTHROUGH: (0.135, 0.090, 0.180),
}


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _mix_seed(sim_seed: int, turn: int, front_id: str, battle_idx: int) -> int:
    src = f"{sim_seed}|{turn}|{front_id}|{battle_idx}".encode()
    return int.from_bytes(hashlib.sha256(src).digest()[:8], "big", signed=False)


def _uniform(seed: int, lo: float, hi: float, salt: int = 0) -> float:
    """[lo, hi] 均匀取值。salt 用于同一主种子衍生多个数。"""
    src = f"{seed}|{salt}".encode()
    v = int.from_bytes(hashlib.sha256(src).digest()[:8], "big", signed=False)
    frac = v / float(2 ** 64)
    return lo + (hi - lo) * frac


def _distribute(total: int, weights: dict[str, int]) -> dict[str, int]:
    """按 weights 比例分配 total，舍入差e归入权重最大的国家（§11.3）。"""
    if total <= 0 or not weights:
        return {k: 0 for k in weights}
    total_w = sum(weights.values())
    if total_w <= 0:
        return {k: 0 for k in weights}
    out = {k: int(total * v / total_w) for k, v in weights.items()}
    diff = total - sum(out.values())
    if diff != 0:
        biggest = max(weights.keys(), key=lambda k: (weights[k], k))
        out[biggest] += diff
    return out


def _outcome_from_score(score: float) -> BattleOutcome:
    if score >= 0.55:
        return BattleOutcome.DECISIVE_ATTACKER_WIN
    if score >= 0.20:
        return BattleOutcome.TACTICAL_ATTACKER_WIN
    if score >= -0.20:
        return BattleOutcome.STALEMATE
    if score >= -0.55:
        return BattleOutcome.ATTACK_FAILED
    return BattleOutcome.ATTACK_DISASTER


# v1.35：战报中文文案，与 frontend/src/i18n/labels.ts 保持一致。ATTACK_DISASTER 指
# combat_score ≤ -0.55 的进攻方惨败结果，不是系统错误或异常。
BATTLE_OUTCOME_LABEL_ZH = {
    BattleOutcome.DECISIVE_ATTACKER_WIN: "进攻方决定性胜利",
    BattleOutcome.TACTICAL_ATTACKER_WIN: "进攻方战术胜利",
    BattleOutcome.STALEMATE: "双方僵持",
    BattleOutcome.ATTACK_FAILED: "进攻失败",
    BattleOutcome.ATTACK_DISASTER: "进攻惨败",
}


def _outcome_label(outcome: BattleOutcome) -> str:
    """把战斗结果枚举转为中文战报文案，未收录的枚举回退为其原始值。"""
    return BATTLE_OUTCOME_LABEL_ZH.get(outcome, getattr(outcome, "value", str(outcome)))


def _posture_factor(action: MilitaryAction) -> tuple[float, str]:
    if action is MilitaryAction.HOLD:
        return 1.08, "HOLD 防御姿态"
    if action in (MilitaryAction.PROBE, MilitaryAction.ASSAULT, MilitaryAction.BREAKTHROUGH):
        return 0.95, "防守方同时在进攻，防线松动"
    if action is MilitaryAction.WITHDRAW:
        return 0.85, "防守方主动撤退"
    return 1.00, "常规部署"


def _index_prior_events(prior_events: Iterable[DomainEvent], turn: int):
    recon_prev: set[tuple[str, str]] = set()  # (front_id, country_id)
    raid_effects: dict[tuple[str, str], bool] = {}  # (front_id, victim) -> with_recon
    prev_battle_fronts: set[str] = set()
    # 11.10 步 6：本回合 UPKEEP 的 economy.fiscal_crisis → 本国前线 supply 上限折扣
    deficit_by_country: dict[str, float] = {}
    non_agg_last_turn: set[frozenset[str]] = set()  # 临时留给 surprise——仅展示用，不使用
    for ev in prior_events:
        if ev.turn == turn and ev.type == "economy.fiscal_crisis":
            ratio = float(ev.numeric_impact.get("deficit_ratio", 0.0))
            for cid in ev.actor_country_ids:
                deficit_by_country[cid] = max(deficit_by_country.get(cid, 0.0), ratio)
            continue
        if ev.turn != turn - 1:
            continue
        if ev.type == "military.recon":
            fid = ev.numeric_impact.get("front_id")
            if fid and ev.actor_country_ids:
                recon_prev.add((fid, ev.actor_country_ids[0]))
        elif ev.type == "military.supply_raided":
            fid = ev.numeric_impact.get("front_id")
            vid = ev.numeric_impact.get("victim_country_id")
            wr = bool(ev.numeric_impact.get("with_recon", False))
            if fid and vid:
                key = (fid, vid)
                # 多条取最低补给一条 = with_recon=True 优先（因其因子更低）
                raid_effects[key] = raid_effects.get(key, False) or wr
        elif ev.type == "war.battle_resolved":
            fid = ev.numeric_impact.get("front_id")
            if fid:
                prev_battle_fronts.add(fid)
    return recon_prev, raid_effects, prev_battle_fronts, deficit_by_country


def _low_intel_confidence(world: WorldState, cid: str, defenders: list[str]) -> bool:
    """§11.1 第 2 行：攻方对敌军兵力的 IntelEstimate.confidence < 0.40。

    只在确实存在该项估计时生效；无估计时不命中（保持“其他”行的 1.00）。
    """
    confs = [
        e.confidence for e in world.intel_estimates
        if e.observer_country_id == cid
        and e.subject_type == "country"
        and e.subject_id in defenders
        and e.metric == "manpower_mobilized"
    ]
    return bool(confs) and min(confs) < 0.40


def _diplomatic_deception(
    world: WorldState, turn: int, war, attackers: list[str], defender: str,
) -> bool:
    """§11.2 外交欺骗：开战当回合首次进攻，且攻方与防方此前已有生效的
    NON_AGGRESSION / ALLIANCE（本回合宣战或撕毁后首次进攻，仅开战后第一回合生效）。
    """
    if war is None or war.start_turn != turn:
        return False
    for ag in world.agreements.values():
        if ag.type not in (TreatyType.NON_AGGRESSION, TreatyType.ALLIANCE):
            continue
        if ag.start_turn >= turn:      # 必须是本回合之前已生效的条约
            continue
        parties = set(ag.parties)
        if defender in parties and any(a in parties for a in attackers):
            return True
    return False


def _intelligence_factor(
    cid: str, front_id: str, recon_prev: set, low_confidence: bool = False,
) -> tuple[float, str]:
    # §11.1：按顶到底取第一个命中的条件
    if (front_id, cid) in recon_prev:
        return 1.05, "情报优势（上回合侦察）"
    if low_confidence:
        return 0.95, "情报匠乏（敌军兵力估计可信度不足）"
    return 1.00, "情报均势"


def _surprise_bonus(
    front_id: str, attackers: list[str], defender: str,
    committed_total: int, defending_total: int,
    recon_prev: set, prev_battle_fronts: set,
    deception: bool = False,
) -> tuple[float, list[dict]]:
    items: list[dict] = []
    total = 0.0
    att_recon = any((front_id, a) in recon_prev for a in attackers)
    def_recon = (front_id, defender) in recon_prev
    if att_recon and not def_recon:
        items.append({"item": "侦察优势", "value": 0.10})
        total += 0.10
    if defending_total < 0.30 * max(committed_total, 1):
        items.append({"item": "部署不足", "value": 0.10})
        total += 0.10
    if deception:
        items.append({"item": "外交欺骗", "value": 0.10})
        total += 0.10
    if def_recon and not att_recon:
        items.append({"item": "防方预警", "value": -0.10})
        total -= 0.10
    if front_id in prev_battle_fronts:
        items.append({"item": "已经交火", "value": -0.05})
        total -= 0.05
    return _clamp(total, -0.15, 0.20), items


def _mk_event(
    world: WorldState, turn: int, seq: int, *,
    type: str, actor: list[str], subject: list[str], desc: str,
    numeric: dict, domain: EventDomain = EventDomain.WAR,
    visibility: EventVisibility | None = None,
) -> DomainEvent:
    return DomainEvent(
        simulation_id=world.simulation.id, turn=turn, sequence=seq,
        phase=TurnPhase.COMBAT, domain=domain, type=type,
        actor_country_ids=actor, subject_ids=subject,
        description=desc[:2000], numeric_impact=numeric,
        visibility=visibility or EventVisibility.public(),
    )


# ---------------------------------------------------------- 主入口
def apply_combat(
    world: WorldState,
    turn: int,
    commands_by_country: dict[str, TurnCommandSet],
    *,
    prior_events: Iterable[DomainEvent] = (),
    seq_start: int = 0,
    # v2.0 §9.4：接收执行上下文以统一四个执行入口的签名。WAR_OVERCOMMIT 的效果
    # 已在 effective_command 的 commitment 上物化，本阶段无需再读；保留参数供
    # Commit 8 的阳奉阴违检测接入，且 None 时行为与 v1.46 完全一致。
    execution_context: Mapping[str, ExecutionContext] | None = None,
) -> tuple[WorldState, list[DomainEvent], list[Battle]]:
    events: list[DomainEvent] = []
    battles: list[Battle] = []
    seq = seq_start
    sim_seed = int(world.simulation.random_seed)

    recon_prev, raid_effects, prev_battle_fronts, deficit_by_country = _index_prior_events(
        list(prior_events), turn
    )

    # 先扫一遍：每前线为参战国预先计算 supply_ratio，写入 front.supply_by_country
    # 重新用与下面同一公式，保证一致
    battle_idx_by_front: dict[str, int] = {fid: 0 for fid in world.fronts}

    for front_id in sorted(world.fronts.keys()):
        front = world.fronts[front_id]
        war = world.wars.get(front.war_id)
        if war is None or war.status is not WarStatus.ACTIVE:
            continue

        # 预计算 supply（含 RAID_SUPPLY 惩罚）
        supply_by_cid: dict[str, float] = {}
        for cid in front.side_a_countries + front.side_b_countries:
            c = world.countries.get(cid)
            if not c:
                continue
            side_borders = (front.border_regions_a if cid in front.side_a_countries
                            else front.border_regions_b)
            infra = (sum(world.regions[rid].infrastructure for rid in side_borders)
                     / max(1, len(side_borders))) if side_borders else 0.0
            cmd = commands_by_country.get(cid)
            # v1.35：一个国家可能同时有最多 3 个主军事动作，取其中需求最大的一个作为本前线补给需求乘数。
            op = max(
                (_SUPPLY_OP_MULT.get(mil.action, 1.00) for mil in cmd.military),
                default=1.00,
            ) if cmd else 1.00
            deployed = front.deployment_by_country.get(cid, 0)
            # 上游 §8.5：supply_demand 以 deployed 为基数，目前回合行动乘 op_mult；
            # supply_capacity 中 logistics_capacity 以 logistics_troop_unit 为尺度（§11.9）。
            supply_demand = deployed * op
            supply_capacity = (
                c.logistics_capacity
                * world.military_constants.logistics_troop_unit
                * (0.5 + 0.5 * infra)
            )
            if supply_demand <= 0:
                ratio = 1.10
            else:
                ratio = _clamp(supply_capacity / supply_demand, 0.25, 1.10)
            # 11.10 步 6：本回合财政赤字压低本国全部前线的补给上限
            deficit_ratio = deficit_by_country.get(cid, 0.0)
            if deficit_ratio > 0:
                ratio *= 1.0 - 0.30 * deficit_ratio
            key = (front_id, cid)
            if key in raid_effects:
                factor = (world.military_constants.raid_supply_factor_with_recon
                          if raid_effects[key]
                          else world.military_constants.raid_supply_factor)
                ratio *= factor
            supply_by_cid[cid] = ratio
            front.supply_by_country[cid] = ratio

        # 收集本前线上的进攻命令（按目标地区分组）
        attacks_by_region: dict[str, list[tuple[str, MilitaryAction, float]]] = {}
        border_all = set(front.border_regions_a) | set(front.border_regions_b)
        for cid in sorted(commands_by_country.keys()):
            cmd = commands_by_country[cid]
            for mil in cmd.military:
                action = mil.action
                if action not in _OPERATION_FACTOR:
                    continue
                target = mil.target_id
                if not target or target not in border_all:
                    continue
                region = world.regions.get(target)
                if region is None:
                    continue
                # 进攻必须针对敌方控制区
                same_side = (cid in front.side_a_countries and region.controller_country_id in front.side_a_countries) \
                         or (cid in front.side_b_countries and region.controller_country_id in front.side_b_countries)
                if same_side:
                    continue
                # 供给降级处理
                sup = supply_by_cid.get(cid, 1.0)
                if sup < 0.40:
                    events.append(_mk_event(world, turn, seq,
                        type="military.action_downgraded",
                        actor=[cid], subject=[target],
                        desc=f"{cid} 在 {front_id} 补给不足，进攻降级为 HOLD",
                        numeric={"reason": "supply_below_0.40", "supply": sup,
                                 "from": action.value, "to": MilitaryAction.HOLD.value,
                                 "front_id": front_id}))
                    seq += 1
                    continue
                if action is MilitaryAction.BREAKTHROUGH and sup < 0.60:
                    events.append(_mk_event(world, turn, seq,
                        type="military.action_downgraded",
                        actor=[cid], subject=[target],
                        desc=f"{cid} 在 {front_id} 补给不足，突破降级为常规进攻",
                        numeric={"reason": "supply_below_0.60", "supply": sup,
                                 "from": action.value, "to": MilitaryAction.ASSAULT.value,
                                 "front_id": front_id}))
                    seq += 1
                    action = MilitaryAction.ASSAULT
                commitment = mil.commitment
                if commitment is None:
                    commitment = _DEFAULT_COMMITMENT[action]
                attacks_by_region.setdefault(target, []).append((cid, action, float(commitment)))

        # 按目标地区字典序递交战斗
        for target_region in sorted(attacks_by_region.keys()):
            participants = attacks_by_region[target_region]
            region = world.regions[target_region]
            # 归一行动 = 最强
            merged_action = max((a for _, a, _ in participants), key=lambda a: _ACTION_STRENGTH[a])
            attacker_countries = sorted({cid for cid, _, _ in participants})
            # 防方 = 控制国
            def_cid = region.controller_country_id
            defender_countries = [def_cid] if def_cid else []
            if not defender_countries:
                continue

            # committed_troops 与 defending_troops
            committed_troops: dict[str, int] = {}
            for cid, _, commitment in participants:
                deployed = front.deployment_by_country.get(cid, 0)
                committed_troops[cid] = max(0, int(deployed * commitment))
            total_committed = sum(committed_troops.values())
            if total_committed <= 0:
                continue

            defending_troops: dict[str, int] = {
                cid: front.deployment_by_country.get(cid, 0) for cid in defender_countries
            }
            total_defending = max(1, sum(defending_troops.values()))

            operation_factor = _OPERATION_FACTOR[merged_action]

            # intelligence_factor（多国取均值）
            int_pairs = [
                _intelligence_factor(
                    cid, front_id, recon_prev,
                    _low_intel_confidence(world, cid, defender_countries),
                )
                for cid in attacker_countries
            ]
            intelligence_factor = sum(v for v, _ in int_pairs) / len(int_pairs)
            int_reason = "; ".join(r for _, r in int_pairs)

            # v1.35：本回合可能有多个主军事动作，取护方第 1 个槽位作为其姿态代表。
            def_cmd = commands_by_country.get(def_cid)
            def_action = (
                def_cmd.military[0].action
                if def_cmd is not None and def_cmd.military
                else MilitaryAction.HOLD
            )
            posture_factor, posture_reason = _posture_factor(def_action)

            surprise_bonus, surprise_items = _surprise_bonus(
                front_id, attacker_countries, def_cid,
                total_committed, total_defending,
                recon_prev, prev_battle_fronts,
                _diplomatic_deception(world, turn, war, attacker_countries, def_cid),
            )

            # 有效战力
            attack_power = 0.0
            for cid in attacker_countries:
                c = world.countries[cid]
                troops = committed_troops[cid]
                q = 0.70 + 0.60 * c.military_quality
                rdy = 0.60 + 0.60 * front.readiness_by_country.get(cid, c.readiness)
                mor = 0.65 + 0.55 * front.morale_by_country.get(cid, c.morale)
                sup = 0.50 + 0.50 * supply_by_cid.get(cid, 1.0)
                attack_power += troops * q * rdy * mor * sup * operation_factor * intelligence_factor

            defense_power = 0.0
            terrain_factor = _TERRAIN_FACTOR.get(region.terrain, 1.00)
            fort_factor = 1.00 + 0.10 * region.fortification_level
            for cid in defender_countries:
                c = world.countries[cid]
                troops = defending_troops[cid]
                q = 0.70 + 0.60 * c.military_quality
                rdy = 0.60 + 0.60 * front.readiness_by_country.get(cid, c.readiness)
                mor = 0.65 + 0.55 * front.morale_by_country.get(cid, c.morale)
                sup = 0.50 + 0.50 * supply_by_cid.get(cid, 1.0)
                defense_power += troops * q * rdy * mor * sup * terrain_factor * fort_factor * posture_factor

            power_ratio = attack_power / max(defense_power, 1.0)

            # 子种子与随机项
            battle_idx = battle_idx_by_front[front_id]
            rng_seed = _mix_seed(sim_seed, turn, front_id, battle_idx)
            seeded_random = _uniform(rng_seed, -0.18, 0.18, salt=0)
            combat_score = math.log(max(power_ratio, 1e-9)) + surprise_bonus + seeded_random
            outcome = _outcome_from_score(combat_score)

            # 伤亡
            base, min_r, max_r = _CASUALTY[merged_action]
            balance = _clamp(defense_power / max(attack_power, 1.0), 0.5, 2.0)
            att_rate = _clamp(base * math.sqrt(balance), min_r, max_r)
            def_rate = _clamp(base * 0.75 / math.sqrt(balance), min_r * 0.6, max_r)
            att_perturb = _uniform(rng_seed, -0.10, 0.10, salt=1)
            def_perturb = _uniform(rng_seed, -0.10, 0.10, salt=2)
            att_rate = max(0.0, att_rate * (1.0 + att_perturb))
            def_rate = max(0.0, def_rate * (1.0 + def_perturb))
            if outcome in (BattleOutcome.ATTACK_FAILED, BattleOutcome.ATTACK_DISASTER):
                extra = _uniform(rng_seed, 0.01, 0.04, salt=3)
                att_rate += extra

            attacker_losses_total = min(total_committed, int(total_committed * att_rate))
            defender_losses_total = min(total_defending, int(total_defending * def_rate))

            att_losses = _distribute(attacker_losses_total, committed_troops)
            def_losses = _distribute(defender_losses_total, defending_troops)

            # 应用伤亡到前线部署
            for cid, loss in att_losses.items():
                front.deployment_by_country[cid] = max(0, front.deployment_by_country.get(cid, 0) - loss)
                war.total_casualties_by_country[cid] = war.total_casualties_by_country.get(cid, 0) + loss
            for cid, loss in def_losses.items():
                front.deployment_by_country[cid] = max(0, front.deployment_by_country.get(cid, 0) - loss)
                war.total_casualties_by_country[cid] = war.total_casualties_by_country.get(cid, 0) + loss

            # §11.4 防方战后士气：morale_after = clamp(morale_before - loss_rate*1.5, 0.10, 1.0)
            # 该公式对所有战斗结局生效（不仅限于 TACTICAL_ATTACKER_WIN），否则伤亡不会挫伤士气。
            def_troops_before = total_defending
            def_troops_after = sum(max(0, defending_troops[cid] - def_losses.get(cid, 0))
                                   for cid in defender_countries)
            def_morale_after_by_country: dict[str, float] = {}
            for _dcid in defender_countries:
                _m_before = front.morale_by_country.get(_dcid, world.countries[_dcid].morale)
                _rate = def_losses.get(_dcid, 0) / max(1, defending_troops.get(_dcid, 1))
                _m_after = _clamp(_m_before - _rate * 1.5, 0.10, 1.0)
                front.morale_by_country[_dcid] = _m_after
                def_morale_after_by_country[_dcid] = _m_after
            def_morale_after = def_morale_after_by_country.get(
                def_cid, front.morale_by_country.get(def_cid, world.countries[def_cid].morale))

            # 控制权变更判定
            control_changed = False
            extra_retreat_events: list[DomainEvent] = []
            if outcome is BattleOutcome.DECISIVE_ATTACKER_WIN:
                control_changed = True
            elif outcome is BattleOutcome.TACTICAL_ATTACKER_WIN:
                # §11.4 撤退阀值
                if def_morale_after < 0.35 or def_troops_after < 0.40 * def_troops_before:
                    control_changed = True
                    # 额外撤退伤亡 1%~4%
                    extra = _uniform(rng_seed, 0.01, 0.04, salt=4)
                    extra_loss = int(def_troops_after * extra)
                    if extra_loss > 0:
                        weights_after = {cid: max(0, defending_troops.get(cid, 0) - def_losses.get(cid, 0))
                                         for cid in defender_countries}
                        extra_losses = _distribute(extra_loss, weights_after)
                        for cid, loss in extra_losses.items():
                            front.deployment_by_country[cid] = max(0, front.deployment_by_country.get(cid, 0) - loss)
                            war.total_casualties_by_country[cid] = war.total_casualties_by_country.get(cid, 0) + loss
                        extra_retreat_events.append(_mk_event(world, turn, seq,
                            type="war.retreat_extra_losses",
                            actor=defender_countries, subject=[target_region],
                            desc=f"防方从 {target_region} 撤退，额外伤亡 {extra_loss}",
                            numeric={"region_id": target_region, "extra_losses": extra_loss,
                                     "extra_rate": extra, "per_country": extra_losses}))
                        seq += 1
                else:
                    region.control_status = RegionControlStatus.CONTESTED

            events.extend(extra_retreat_events)

            fort_before = region.fortification_level
            if control_changed:
                # 选主控制方：投入最高的国家（平手时取 country_id 字典序）
                new_ctrl = max(committed_troops.items(), key=lambda x: (x[1], -ord(x[0][0])))[0]
                # 上面的 -ord 确保字典序较小的优先——为清晰后面重新确定：
                top = max(v for v in committed_troops.values())
                candidates = sorted([cid for cid, v in committed_troops.items() if v == top])
                new_ctrl = candidates[0]
                region.controller_country_id = new_ctrl
                if region.owner_country_id != new_ctrl:
                    region.control_status = RegionControlStatus.OCCUPIED
                else:
                    region.control_status = RegionControlStatus.NORMAL
                region.occupation_turns = 0
                region.fortification_level = fort_before // 2
                if fort_before > 0:
                    events.append(_mk_event(world, turn, seq,
                        type="military.fortification_damaged",
                        actor=[new_ctrl], subject=[target_region],
                        desc=f"{target_region} 控制权变更，工事 {fort_before} → {region.fortification_level}",
                        numeric={"region_id": target_region,
                                 "fortification_before": fort_before,
                                 "fortification_after": region.fortification_level}))
                    seq += 1
                events.append(_mk_event(world, turn, seq,
                    type="war.region_control_changed",
                    actor=[new_ctrl], subject=[target_region],
                    desc=f"{target_region} 控制权 {def_cid} → {new_ctrl}",
                    numeric={"region_id": target_region,
                             "old_controller": def_cid,
                             "new_controller": new_ctrl,
                             "control_status": region.control_status.value,
                             "war_id": war.id}))
                seq += 1

            front.last_battle_result = outcome

            # 构造 Battle
            inputs = BattleInputs(
                committed_troops=dict(committed_troops),
                defending_troops=dict(defending_troops),
                intelligence_factor=round(intelligence_factor, 4),
                intelligence_factor_reason=int_reason,
                posture_factor=posture_factor,
                posture_factor_reason=posture_reason,
                surprise_bonus=round(surprise_bonus, 4),
                surprise_bonus_items=surprise_items,
            )
            battle_id = f"battle_{uuid.uuid4().hex[:12]}"
            battle = Battle(
                id=battle_id, turn=turn, front_id=front_id, war_id=war.id,
                target_region_id=target_region,
                attacker_countries=attacker_countries,
                defender_countries=defender_countries,
                action=merged_action,
                commitment=max((commitment_v for _, _, commitment_v in participants), default=0.0),
                inputs=inputs,
                combat_score=round(combat_score, 6),
                power_ratio=round(power_ratio, 6),
                surprise_bonus=round(surprise_bonus, 4),
                seeded_random=round(seeded_random, 6),
                rng_seed=rng_seed % (2 ** 63),  # int 存储友好
                outcome=outcome,
                attacker_losses=attacker_losses_total,
                defender_losses=defender_losses_total,
                control_changed=control_changed,
            )
            battles.append(battle)
            events.append(_mk_event(world, turn, seq,
                type="war.battle_resolved",
                actor=attacker_countries, subject=[target_region] + defender_countries,
                desc=f"{target_region}：{merged_action.value}，结果 {_outcome_label(outcome)}",
                numeric={
                    "battle_id": battle_id, "front_id": front_id, "war_id": war.id,
                    "region_id": target_region,
                    "action": merged_action.value,
                    "attacker_countries": attacker_countries,
                    "defender_countries": defender_countries,
                    "attack_power": round(attack_power, 3),
                    "defense_power": round(defense_power, 3),
                    "power_ratio": round(power_ratio, 4),
                    "combat_score": round(combat_score, 4),
                    "seeded_random": round(seeded_random, 4),
                    "surprise_bonus": round(surprise_bonus, 4),
                    "intelligence_factor": round(intelligence_factor, 4),
                    "posture_factor": posture_factor,
                    "outcome": outcome.value,
                    "attacker_losses": attacker_losses_total,
                    "defender_losses": defender_losses_total,
                    "attacker_losses_by_country": att_losses,
                    "defender_losses_by_country": def_losses,
                    "control_changed": control_changed,
                    "rng_seed_hex": f"{rng_seed:016x}",
                }))
            seq += 1
            battle_idx_by_front[front_id] = battle_idx + 1

    # ---------------------------------------------- WITHDRAW（阶段末尾）
    for cid in sorted(commands_by_country.keys()):
        cmd = commands_by_country[cid]
        for mil in cmd.military:
            if mil.action is not MilitaryAction.WITHDRAW:
                continue
                continue
            target = mil.target_id
            if not target or target not in world.fronts:
                continue
            front = world.fronts[target]
            troops = front.deployment_by_country.pop(cid, 0)
            front.readiness_by_country.pop(cid, None)
            front.morale_by_country.pop(cid, None)
            front.supply_by_country.pop(cid, None)
            front.entrenchment_by_country.pop(cid, None)
            world.countries[cid].manpower_mobilized += troops
            events.append(_mk_event(world, turn, seq,
                type="military.withdrew",
                actor=[cid], subject=[target],
                desc=f"{cid} 从前线 {target} 撤回 {troops} 兵",
                numeric={"front_id": target, "troops_withdrawn": troops,
                         "mobilized_after": world.countries[cid].manpower_mobilized}))
            seq += 1

    return world, events, battles


__all__ = ["apply_combat"]
