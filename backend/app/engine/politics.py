"""AFTERMATH 阶段二：疲劳更新、government_status 派生、阈值事件、war_score 与 negotiation_pressure。

对应施工文档 §11.16、§11.18。
实现约束：
- government_status 为纯派生值，仅本模块写；其他模块均不得直写。
- 阈值事件：strike / mutiny / government_crisis 对同国同战争最多一次（通过 prior_events 去重）。
- 不新增字段：negotiation_pressure 仅以事件写出，不持久化（决策包就地重算）。
"""
from __future__ import annotations

from app.domain.enums import (
    BattleOutcome, EventDomain, GovernmentStatus, TurnPhase, WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.world import WorldState


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _mk(sim_id, turn, seq, domain, etype, actors, subjects, desc, ni, vis):
    return DomainEvent(
        simulation_id=sim_id, turn=turn, sequence=seq,
        phase=TurnPhase.AFTERMATH, domain=domain, type=etype,
        actor_country_ids=list(actors), subject_ids=list(subjects),
        description=desc, numeric_impact=ni, visibility=vis,
    )


def _derive_gov_status(stability: float, exhaustion: float, pc) -> GovernmentStatus:
    if stability < pc.crisis_stability or exhaustion > pc.crisis_exhaustion:
        return GovernmentStatus.CRISIS
    if stability < pc.strained_stability or exhaustion > pc.strained_exhaustion:
        return GovernmentStatus.STRAINED
    return GovernmentStatus.STABLE


def _own_losses_this_turn(cur_events, cid: str) -> int:
    total = 0
    for e in cur_events:
        if e.type != "war.battle_resolved":
            continue
        ni = e.numeric_impact or {}
        att = ni.get("attacker_losses_by_country") or {}
        deff = ni.get("defender_losses_by_country") or {}
        total += int(att.get(cid, 0)) + int(deff.get(cid, 0))
    return total


def _control_change_parties(ni: dict) -> tuple[str | None, str | None]:
    """返回 war.region_control_changed 的 (失去方, 取得方)。

    COMBAT 引擎写入 old_controller/new_controller；历史上也存在
    from_country/to_country 的写法，两种口径均兼容，避免 §11.16
    的「丢失地区→战争疲劳」因字段名不一致而静默失效。
    """
    loser = ni.get("old_controller", ni.get("from_country"))
    winner = ni.get("new_controller", ni.get("to_country"))
    return loser, winner


def _lost_regions_this_turn(cur_events, cid: str) -> int:
    lost = 0
    for e in cur_events:
        if e.type != "war.region_control_changed":
            continue
        loser, _winner = _control_change_parties(e.numeric_impact or {})
        if loser == cid:
            lost += 1
    return lost


def _participated_in_battle(cur_events, cid: str) -> bool:
    for e in cur_events:
        if e.type != "war.battle_resolved":
            continue
        ni = e.numeric_impact or {}
        if cid in (ni.get("attacker_losses_by_country") or {}):
            return True
        if cid in (ni.get("defender_losses_by_country") or {}):
            return True
    return False


def _already_triggered(prior_events, etype: str, cid: str, war_id: str) -> bool:
    for e in prior_events or ():
        if e.type != etype:
            continue
        if cid not in e.actor_country_ids:
            continue
        if war_id in e.subject_ids:
            return True
    return False


def _crisis_ever_triggered(prior_events, cur_events, cid: str) -> bool:
    """§11.18：「已触发 domestic.government_crisis」不限于本回合。

    §11.16 规定同一战争内该事件只能触发一次，因此必须回读事件日志，
    否则 negotiation_pressure 下限只会在触发当回合生效一次。不新增字段。
    """
    for e in list(prior_events or ()) + list(cur_events or ()):
        if e.type != "domestic.government_crisis":
            continue
        if cid in e.actor_country_ids:
            return True
    return False


def _war_battle_tally(prior_events, cur_events, war_id: str, cid: str) -> tuple[int, int, int, int]:
    """回返 (win, loss, own_cas, enemy_cas)。代码归属见 §11.18。"""
    win = loss = own_cas = enemy_cas = 0
    for e in list(prior_events or ()) + list(cur_events or ()):
        if e.type != "war.battle_resolved":
            continue
        ni = e.numeric_impact or {}
        if ni.get("war_id") != war_id:
            continue
        outcome = ni.get("outcome")
        att_by = ni.get("attacker_losses_by_country") or {}
        def_by = ni.get("defender_losses_by_country") or {}
        is_attacker = cid in att_by
        is_defender = cid in def_by
        if not (is_attacker or is_defender):
            continue
        own_cas += int(att_by.get(cid, 0)) + int(def_by.get(cid, 0))
        enemy_cas += (
            sum(int(v) for k, v in att_by.items() if k != cid) if is_defender
            else sum(int(v) for k, v in def_by.items() if k != cid)
        )
        if outcome in (BattleOutcome.DECISIVE_ATTACKER_WIN.value,
                       BattleOutcome.TACTICAL_ATTACKER_WIN.value):
            if is_attacker:
                win += 1
            else:
                loss += 1
        elif outcome in (BattleOutcome.ATTACK_FAILED.value,
                         BattleOutcome.ATTACK_DISASTER.value):
            if is_defender:
                win += 1
            else:
                loss += 1
        # STALEMATE：双方不计
    return win, loss, own_cas, enemy_cas


def _war_territory(world: WorldState, war, cid: str) -> tuple[int, int]:
    """(本国占领敌方地区数, 敌方占领本国地区数)。"""
    if cid in war.attackers:
        enemies = set(war.defenders)
    else:
        enemies = set(war.attackers)
    own_occupies = 0
    enemy_occupies = 0
    for r in world.regions.values():
        if r.owner_country_id in enemies and r.controller_country_id == cid:
            own_occupies += 1
        if r.owner_country_id == cid and r.controller_country_id in enemies:
            enemy_occupies += 1
    return own_occupies, enemy_occupies


def _compute_war_score(world: WorldState, war, cid: str,
                      prior_events, cur_events) -> tuple[float, dict]:
    own_occ, enemy_occ = _war_territory(world, war, cid)
    win, loss, own_cas, enemy_cas = _war_battle_tally(prior_events, cur_events, war.id, cid)
    territory_term = 0.10 * (own_occ - enemy_occ)
    battle_term = 0.03 * (win - loss)
    denom = max(1, enemy_cas + own_cas)
    casualty_term = 0.15 * (enemy_cas - own_cas) / denom
    raw = 0.50 + territory_term + battle_term + casualty_term
    score = max(0.0, min(1.0, raw))
    return score, {
        "own_occupies": own_occ, "enemy_occupies": enemy_occ,
        "battle_wins": win, "battle_losses": loss,
        "own_casualties": own_cas, "enemy_casualties": enemy_cas,
        "territory_term": territory_term,
        "battle_term": battle_term,
        "casualty_term": casualty_term,
        "raw": raw, "score": score,
    }


def _compute_neg_pressure(country, war_score: float, forced_min: float = 0.0) -> float:
    raw = (
        0.50 * country.war_exhaustion
        + 0.30 * (1.0 - war_score)
        + 0.20 * (1.0 - country.stability)
    )
    val = max(0.0, min(1.0, raw))
    return max(val, forced_min)


def apply_politics(
    world: WorldState, turn: int, seq_start: int = 0,
    cur_events: list[DomainEvent] | None = None,
    prior_events: list[DomainEvent] | None = None,
) -> tuple[WorldState, list[DomainEvent]]:
    """逐国更新 war_exhaustion 与 government_status；逐战争写 war_score / negotiation_pressure 事件。"""
    pc = world.politics_constants
    events: list[DomainEvent] = []
    seq = seq_start
    sim_id = world.simulation.id
    cur_events = cur_events or []
    prior_events = prior_events or []

    # 阶段一：疲劳更新
    forced_min_pressure: dict[str, float] = {}
    for cid in sorted(world.countries.keys()):
        country = world.countries[cid]
        own_losses = _own_losses_this_turn(cur_events, cid)
        lost_regions = _lost_regions_this_turn(cur_events, cid)
        in_battle = _participated_in_battle(cur_events, cid)
        before_ex = country.war_exhaustion
        # v1.23 收尾（修复项 4）：伤亡项改成「占常备军比例」。
        # 旧口径 exhaustion_per_1k_losses x (伤亡/1000) 是绝对数：格层战争下
        # 单回合伤亡常不足百人，增量不到 0.001，被 exhaustion_decay_no_combat
        # 直接抹平；而且它惩罚大国——同样死 500 人，50 万大军与 5 万小军一样疼。
        # 新口径以「战前常备军」（现存 mobilized + 本回合已损失）为分母。
        standing_army = max(1, country.manpower_mobilized + own_losses)
        casualty_ratio = own_losses / standing_army
        delta = (
            pc.exhaustion_per_casualty_ratio * casualty_ratio
            + pc.exhaustion_per_lost_region * lost_regions
        )
        # v1.20 第二步：处于战争状态本身就消耗国力。原先只有伤亡与失地
        # 才会推高疲劳，格层战斗单格伤亡仅个位数，导致整局 war_exhaustion
        # 恒为 0.000，政府危机与和谈压力形同虚设。
        at_war = bool(world.active_war_enemies(cid))
        if at_war:
            delta += pc.exhaustion_per_war_turn
        if not in_battle:
            delta -= pc.exhaustion_decay_no_combat
        country.war_exhaustion = _clamp01(country.war_exhaustion + delta)
        before_gov = country.government_status
        country.government_status = _derive_gov_status(
            country.stability, country.war_exhaustion, pc,
        )
        events.append(_mk(
            sim_id, turn, seq, EventDomain.DOMESTIC,
            "domestic.exhaustion_updated",
            [cid], [cid],
            f"{cid} war_exhaustion {before_ex:.3f} → {country.war_exhaustion:.3f}",
            {
                "exhaustion_before": before_ex,
                "exhaustion_after": country.war_exhaustion,
                "own_losses": own_losses,
                # v1.23 收尾：新口径的两个中间量入事件，否则前端只看到一个
                # delta，无法解释「为什么这回合疲劳跳了这么多」。
                "standing_army": standing_army,
                "casualty_ratio": round(casualty_ratio, 6),
                "lost_regions": lost_regions,
                "in_battle": in_battle,
                "delta": delta,
            },
            EventVisibility.public(),
        ))
        seq += 1
        if before_gov != country.government_status:
            events.append(_mk(
                sim_id, turn, seq, EventDomain.DOMESTIC,
                "domestic.government_status_changed",
                [cid], [cid],
                f"{cid} government_status {before_gov.value} → {country.government_status.value}",
                {
                    "before": before_gov.value,
                    "after": country.government_status.value,
                    "stability": country.stability,
                    "war_exhaustion": country.war_exhaustion,
                },
                EventVisibility.public(),
            ))
            seq += 1

        # 阈值事件：逐参战均判定，同事件同战争最多一次
        for war_id, war in world.wars.items():
            if cid not in war.attackers and cid not in war.defenders:
                continue
            # strike
            if country.war_exhaustion > 0.80 and not _already_triggered(
                prior_events, "domestic.strike", cid, war_id,
            ):
                events.append(_mk(
                    sim_id, turn, seq, EventDomain.DOMESTIC,
                    "domestic.strike",
                    [cid], [cid, war_id],
                    f"{cid} 罢工（war_id={war_id}）：下回合税收 × 0.90",
                    {"war_id": war_id, "war_exhaustion": country.war_exhaustion},
                    EventVisibility.public(),
                )); seq += 1
            # mutiny
            if (country.war_exhaustion > 0.85 and country.stability < 0.40
                and not _already_triggered(prior_events, "domestic.mutiny", cid, war_id)):
                # 退兵五%
                loss = int(round(country.manpower_mobilized * 0.05))
                country.manpower_mobilized -= loss
                country.manpower_available += loss
                for f in world.fronts.values():
                    if cid in f.morale_by_country:
                        f.morale_by_country[cid] = _clamp01(
                            f.morale_by_country[cid] - 0.10,
                        )
                events.append(_mk(
                    sim_id, turn, seq, EventDomain.DOMESTIC,
                    "domestic.mutiny",
                    [cid], [cid, war_id],
                    f"{cid} 兵变（war_id={war_id}）：已动员退回 {loss}；前线士气 -0.10",
                    {"war_id": war_id, "manpower_returned": loss,
                     "war_exhaustion": country.war_exhaustion,
                     "stability": country.stability},
                    EventVisibility.public(),
                )); seq += 1
            # government_crisis
            if (country.war_exhaustion > 0.90 and country.stability < 0.30
                and not country.government_crisis_ever_triggered
                and not _already_triggered(
                    prior_events, "domestic.government_crisis", cid, war_id,
                )):
                before_stab = country.stability
                country.stability = _clamp01(country.stability - 0.10)
                country.government_crisis_ever_triggered = True
                # 重算 government_status（本回合发生改变）
                country.government_status = _derive_gov_status(
                    country.stability, country.war_exhaustion, pc,
                )
                forced_min_pressure[cid] = max(
                    forced_min_pressure.get(cid, 0.0), 0.85,
                )
                events.append(_mk(
                    sim_id, turn, seq, EventDomain.DOMESTIC,
                    "domestic.government_crisis",
                    [cid], [cid, war_id],
                    f"{cid} 政府危机（war_id={war_id}）：stability {before_stab:.2f} → {country.stability:.2f}",
                    {"war_id": war_id,
                     "stability_before": before_stab,
                     "stability_after": country.stability,
                     "war_exhaustion": country.war_exhaustion,
                     "negotiation_pressure_floor": 0.85},
                    EventVisibility.public(),
                )); seq += 1

    # 阶段二：每场 ACTIVE 战争重算 war_score / negotiation_pressure
    for war_id in sorted(world.wars.keys()):
        war = world.wars[war_id]
        if war.status is WarStatus.ENDED:
            continue
        participants = list(war.attackers) + list(war.defenders)
        for cid in participants:
            if cid not in world.countries:
                continue
            country = world.countries[cid]
            score, detail = _compute_war_score(
                world, war, cid, prior_events, cur_events,
            )
            war.war_score_by_country[cid] = score
            floor_pressure = forced_min_pressure.get(cid, 0.0)
            if _crisis_ever_triggered(prior_events, cur_events, cid) or country.government_crisis_ever_triggered:
                floor_pressure = max(floor_pressure, 0.85)
            neg = _compute_neg_pressure(country, score, floor_pressure)
            events.append(_mk(
                sim_id, turn, seq, EventDomain.WAR,
                "war.score_updated",
                [cid], [war_id, cid],
                f"{cid} war_score={score:.3f} negotiation_pressure={neg:.3f}",
                {"war_id": war_id, "country_id": cid,
                 "war_score": score,
                 "negotiation_pressure": neg, **detail},
                EventVisibility.public(),
            )); seq += 1

    return world, events
