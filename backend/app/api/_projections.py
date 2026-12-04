"""视角投影：将 WorldState 按 Viewpoint 过滤为前端安全的 DTO（Step 9 §3.4/11.25）.

* GOD_VIEW — 返回精确真值（含秘密消息、精确兵力、BattleInputs 全倍率）。
* COUNTRY_VIEW — 隐藏：秘密消息、他国精确兵力（以 IntelEstimate 档位替代）、
  BattleBreakdown 中敌方倍率（完全不出现，非置空）。

所有 _band 变量按 §11.25 映射表产生。
"""
from __future__ import annotations

from typing import Any, Optional

from app.agents.bands import normalized_band
from app.agents.lexicon import (
    era_key,
    facility_key,
    legacy_key,
    lookup_term,
    policy_key,
    policy_option_key,
    tech_key,
)
from app.domain.court import COURT_SEAT_ORDER, CourtState, TrustReadback
from app.domain.court_ruleset import court_ruleset
from app.domain.court_minutes import CourtMinute
from app.domain.enums import EventVisibility, Viewpoint
from app.domain.legacy_policy import active_option, policy_rules, policy_state
from app.domain.models import Battle
from app.domain.relations_ledger import is_archived, ledger_rules
from app.domain.tech import tech_rules, tech_state
from app.domain.world import WorldState
from app.engine.court_minutes import advisory_line_texts


# ──────────────────────────────────────────────── §11.25 band 映射 ──────────

def _unit_band(v: float) -> str:
    """归一化字段 [0,1] → 档位词 (shared frontend + prompt)."""
    if v < 0.25:
        return "很低"
    if v < 0.45:
        return "偏低"
    if v < 0.65:
        return "中等"
    if v < 0.85:
        return "较高"
    return "很高"


def _magnitude_band(v: int, baseline: int) -> str:
    """量级字段 (treasury/food/troops) → 档位词，按 baseline 倍数分级."""
    if baseline <= 0:
        return "未知"
    ratio = v / baseline
    if ratio >= 1.5:
        return "充裕"
    if ratio >= 0.8:
        return "尚可"
    if ratio >= 0.4:
        return "吃紧"
    return "告急"


def confidence_to_interval(confidence: float, true_value: float) -> dict:
    """§11.25 IntelEstimate 展示区间 — 前后端共用同一函数 (CONTRACT).

    Returns dict with keys: display (str), interval_min, interval_max (float | None).
    Region must contain true_value for confidence >= 0.40.
    """
    if confidence >= 0.80:
        spread = true_value * 0.10
        return {
            "display": "高可信",
            "interval_min": max(0.0, true_value - spread),
            "interval_max": true_value + spread,
        }
    if confidence >= 0.60:
        spread = true_value * 0.25
        return {
            "display": "中等",
            "interval_min": max(0.0, true_value - spread),
            "interval_max": true_value + spread,
        }
    if confidence >= 0.40:
        spread = true_value * 0.50
        return {
            "display": "粗估",
            "interval_min": max(0.0, true_value - spread),
            "interval_max": true_value + spread,
        }
    # < 0.40: only qualitative band, no interval
    if true_value < 0.25:
        qual = "弱"
    elif true_value < 0.55:
        qual = "中"
    elif true_value < 0.80:
        qual = "强"
    else:
        qual = "很强"  # fixed: was "未知" which is semantically wrong for high values
    return {"display": "低可信", "qualitative": qual, "interval_min": None, "interval_max": None}


# ──────────────────────────────────────────────── 事件可见性过滤 ──────────

def filter_event_visible(event_payload: dict, viewpoint: Viewpoint, country_id: str | None) -> bool:
    """判断一条 DomainEvent (dict) 对该视角/国家是否可见."""
    vis = event_payload.get("visibility")
    # 当前 DomainEvent 使用 {mode, country_ids}；兼容早期字符串/列表存档。
    if isinstance(vis, dict):
        mode = vis.get("mode")
        country_ids = vis.get("country_ids", [])
        if mode == "god":
            return viewpoint == Viewpoint.GOD_VIEW
        if mode == "public":
            return True
        if mode == "restricted":
            return viewpoint == Viewpoint.GOD_VIEW or (country_id is not None and country_id in country_ids)
        return viewpoint == Viewpoint.GOD_VIEW
    if vis == EventVisibility.GOD.value:
        return viewpoint == Viewpoint.GOD_VIEW
    if vis == EventVisibility.PUBLIC.value:
        return True
    # list[country_id]
    if isinstance(vis, list):
        if viewpoint == Viewpoint.GOD_VIEW:
            return True
        return country_id is not None and country_id in vis
    return viewpoint == Viewpoint.GOD_VIEW  # fallback: treat unknown as GOD-only


# ──────────────────────────────────────────────── Battle 投影 ──────────────

def project_battle(battle: Battle, viewpoint: Viewpoint, country_id: str | None) -> dict:
    """BattleBreakdown 投影 — COUNTRY_VIEW 完全隐藏敌方倍率 (§11.25 §11.28).

    * GOD_VIEW: 返回完整 battle.model_dump()
    * COUNTRY_VIEW: 仅保留 attacker_side 倍率与己方兵力/伤亡;
      敌方 BattleInputs 字段整个键不出现 (非置空).
    """
    raw: dict = battle.model_dump()
    if viewpoint == Viewpoint.GOD_VIEW:
        return raw

    # COUNTRY_VIEW: strip enemy BattleInputs detail
    if country_id is None:
        # no country specified → strip all sensitive fields
        raw.pop("inputs", None)
        return raw

    is_attacker = country_id in battle.attacker_countries
    inputs: dict | None = raw.get("inputs")
    if inputs:
        safe_inputs: dict = {}
        if is_attacker:
            # show own (attacker) side only
            own_keys = [
                "committed_troops", "attack_power", "intelligence_factor",
                "surprise_bonus", "operation_factor",
            ]
        else:
            # defender side
            own_keys = [
                "defending_troops", "defense_power", "posture_factor",
                "terrain_factor", "fortification_factor",
            ]
        for k in own_keys:
            if k in inputs:
                safe_inputs[k] = inputs[k]
        safe_inputs["note"] = "敌方倍率仅上帝视角可见"
        raw["inputs"] = safe_inputs
    return raw


_ATTACKER_SAFE_INPUT_KEYS = (
    "committed_troops", "attack_power", "intelligence_factor",
    "surprise_bonus", "operation_factor",
)
_DEFENDER_SAFE_INPUT_KEYS = (
    "defending_troops", "defense_power", "posture_factor",
    "terrain_factor", "fortification_factor",
)


def redact_raw_battle(raw: dict, viewer_country_id: str | None) -> dict:
    """对未能通过 Battle 模型校验的存档 payload 做国家视角裁剪。

    project_battle 只能处理已成功校验的 Battle 对象；当存档 payload 因历史
    结构差异无法校验时，仍需按同一契约裁剪：国家视角下敌方 BattleInputs
    字段整个键不出现（非置空），遵守 §11.25 / §11.28。

    Args:
        raw: 从 battles 表反序列化得到的 battle 字典。
        viewer_country_id: 观察者国家 id；None 时剔除整个 inputs。

    Returns:
        dict: 裁剪后的新字典（不修改入参）。
    """
    out = dict(raw)
    if viewer_country_id is None:
        out.pop("inputs", None)
        return out
    inputs = out.get("inputs")
    if not isinstance(inputs, dict):
        return out
    attackers = out.get("attacker_countries") or []
    is_attacker = viewer_country_id in attackers
    own_keys = _ATTACKER_SAFE_INPUT_KEYS if is_attacker else _DEFENDER_SAFE_INPUT_KEYS
    safe = {k: inputs[k] for k in own_keys if k in inputs}
    safe["note"] = "敌方倍率仅上帝视角可见"
    out["inputs"] = safe
    return out


# ------------------------- Step 13：服务端裁剪辅助（§11.25）-------------------------

def country_bands(country, baseline_country=None) -> dict:
    """服务端统一计算国家级 band 字段（§11.25）。

    Args:
        country: 当前 Country 对象。
        baseline_country: 回合 0 快照中的同一国家，作为量级字段 baseline；
            None 时以自身当前值为 baseline。

    Returns:
        dict: stability_band / war_exhaustion_band / military_quality_band /
            treasury_band / food_band。
    """
    base = baseline_country if baseline_country is not None else country
    return {
        "stability_band": _unit_band(country.stability),
        "war_exhaustion_band": _unit_band(country.war_exhaustion),
        "military_quality_band": _unit_band(country.military_quality),
        "treasury_band": _magnitude_band(int(country.treasury), int(base.treasury)),
        "food_band": _magnitude_band(int(country.food_stock), int(base.food_stock)),
    }


def visible_front_countries(front, viewer_country_id: str | None) -> set[str]:
    """国家视角下 viewer 在某前线可见的国家 id 集合（自方阵营）。"""
    if viewer_country_id is None:
        return set(front.side_a_countries) | set(front.side_b_countries)
    if viewer_country_id in front.side_a_countries:
        return set(front.side_a_countries)
    if viewer_country_id in front.side_b_countries:
        return set(front.side_b_countries)
    return set()


_FRONT_PER_COUNTRY_KEYS = (
    "deployment_by_country",
    "supply_by_country",
    "entrenchment_by_country",
    "readiness_by_country",
    "morale_by_country",
)


def clip_front(front, viewpoint: Viewpoint, viewer_country_id: str | None) -> dict:
    """前线投影：国家视角下剔除敌方 country_id 键（Step 11 遗留加固项）。

    上帝视角原样返回；国家视角仅保留自方阵营精确数值，并补上
    enemy_deployment_band 汇总档位。

    Returns:
        dict: 裁剪后的 front 投影字典。
    """
    fd = front.model_dump()
    if viewpoint != Viewpoint.COUNTRY_VIEW:
        return fd
    allowed = visible_front_countries(front, viewer_country_id)
    enemy_troops = sum(int(v) for k, v in front.deployment_by_country.items() if k not in allowed)
    own_troops = sum(int(v) for k, v in front.deployment_by_country.items() if k in allowed)
    for key in _FRONT_PER_COUNTRY_KEYS:
        src = fd.get(key) or {}
        fd[key] = {k: v for k, v in src.items() if k in allowed}
    # 当己方兵力为 0 时，用指标最小值 100 作为 baseline 避免模拟分布错误
    fd["enemy_deployment_band"] = _magnitude_band(enemy_troops, max(100, own_troops))
    fd["_country_view_clipped"] = True
    return fd



# ──────────────────────────────────────────────── 六边形格投影（v1.18）───

def project_hex_cell(cell, viewpoint: Viewpoint, country_id: str | None, baseline: int) -> dict:
    """单个六边形格的只读投影，供前端“选中单个格子”使用。

    视角规则与 Country 投影保持一致：格子驻军属于精确兵力，
    COUNTRY_VIEW 下他国格子只给档位词，本国格子给真值；GOD_VIEW 全给真值。
    """
    d = cell.model_dump()
    if viewpoint == Viewpoint.COUNTRY_VIEW and country_id and cell.controller_country_id != country_id:
        d.pop("garrison", None)
        d["garrison_band"] = _magnitude_band(int(cell.garrison or 0), baseline)
        d["_country_view_redacted"] = True
    return d


def _term_projection(key: str, lexicon: dict[str, Any]) -> dict[str, str]:
    hit = lookup_term(key, lexicon=lexicon)
    return {
        "key": hit.key,
        "term": hit.term,
        "resolved_from": hit.resolved_from,
    }


def project_country_civ(
    world: WorldState, country_id: str, *, full: bool
) -> dict[str, Any] | None:
    """B5 国级文明层只读投影；兼容模式整体缺省。"""
    ruleset_id = str(getattr(world, "ruleset_id", "") or "")
    if not ruleset_id:
        return None
    rs = court_ruleset(world)
    lexicon = dict(getattr(rs, "lexicon", None) or {})
    t_rules = tech_rules(world)
    t_state = tech_state(world, country_id)
    era_id = str(getattr(t_state, "era", "") or "")
    data: dict[str, Any] = {"ruleset_id": ruleset_id}
    if era_id:
        data["era_id"] = era_id
        data["era_term"] = _term_projection(era_key(era_id), lexicon)

    # 他国的 COUNTRY_VIEW 只看公开时代；其余长期真值不下发。
    if not full:
        return data

    unlocked = set(getattr(t_state, "unlocked", ()) or ())
    progress = dict(getattr(t_state, "progress", None) or {})
    focus = str(getattr(t_state, "current_focus", "") or "")
    techs: list[dict[str, Any]] = []
    if t_rules is not None:
        for spec in t_rules.techs:
            if spec.id not in unlocked and spec.id not in progress and spec.id != focus:
                continue
            techs.append({
                "tech_id": spec.id,
                "term": _term_projection(tech_key(spec.id), lexicon),
                "completed": spec.id in unlocked,
                "is_focus": spec.id == focus,
                "progress_points": float(progress.get(spec.id, 0.0) or 0.0),
                "cost_points": spec.cost,
            })
    data["techs"] = techs

    queue = list((getattr(world, "works_queue", None) or {}).get(country_id, ()))
    data["works_queued_count"] = len(queue)
    data["works_queue"] = [
        {
            "order_id": item.order_id,
            "facility": item.facility.value,
            "facility_term": _term_projection(facility_key(item.facility), lexicon),
            "cell_key": item.cell_key,
            "priority": item.priority,
            "status": item.status.value,
            "progress": item.progress,
            "blocked_reason": item.blocked_reason,
        }
        for item in sorted(queue, key=lambda item: (item.priority, item.order_id))
    ]
    allocation = (getattr(world, "civ_allocation", None) or {}).get(country_id)
    if allocation is not None:
        data["research_share"] = float(allocation.research_share)
        data["allocation"] = allocation.model_dump(mode="json")

    p_rules = policy_rules(world)
    p_state = policy_state(world, country_id)
    axes: list[dict[str, Any]] = []
    if p_rules is not None:
        for axis in p_rules.axes:
            option = (
                active_option(p_rules, p_state, axis.id)
                if p_state is not None
                else axis.option(axis.default_option)
            )
            option_id = option.id if option is not None else axis.default_option
            axes.append({
                "axis_id": axis.id,
                "axis_term": _term_projection(policy_key(axis.id), lexicon),
                "option_id": option_id,
                "option_term": _term_projection(
                    policy_option_key(axis.id, option_id), lexicon
                ),
                "changed_turn": int(
                    (getattr(p_state, "changed_turn", None) or {}).get(axis.id, 0)
                ),
            })
    data["policy_axes"] = axes
    data["policy_axis_terms"] = [axis["option_term"] for axis in axes]
    legacies = list(getattr(p_state, "legacies", ()) or ())
    data["legacies"] = [
        {
            "legacy_id": mark.kind,
            "term": _term_projection(legacy_key(mark.kind), lexicon),
            "turn": int(mark.turn),
            "note": mark.note,
        }
        for mark in sorted(legacies, key=lambda mark: (mark.turn, mark.kind))
    ]
    goal = getattr(p_state, "reign_goal", None)
    if goal is not None:
        data["reign_goal"] = goal.model_dump(mode="json")
    goal_result = (getattr(world, "reign_goal_results", None) or {}).get(country_id)
    if goal_result is not None:
        data["reign_goal_result"] = goal_result.model_dump(mode="json")

    l_rules = ledger_rules(world)
    ledger_entries = []
    for pair, ledger in sorted((getattr(world, "relation_ledger", None) or {}).items()):
        if country_id not in pair.split("|"):
            continue
        for entry in ledger.entries:
            raw = entry.model_dump(mode="json")
            raw["archived"] = bool(l_rules is not None and is_archived(entry, l_rules))
            ledger_entries.append(raw)
    ledger_entries.sort(key=lambda item: (item.get("opened_turn", 0), item.get("entry_id", "")))
    data["ledger_entry_count"] = len(ledger_entries)
    data["ledger_entries"] = ledger_entries

    routes = [
        route for route in (getattr(world, "trade_routes", None) or ())
        if country_id in route.pair_key.split("|")
    ]
    data["trade_routes"] = [route.model_dump(mode="json") for route in routes]
    route_cells = {key for route in routes for key in route.path_cell_keys}
    data["blockades"] = [
        mark.model_dump(mode="json")
        for _, mark in sorted((getattr(world, "blockades", None) or {}).items())
        if mark.by_country_id == country_id or mark.cell_key in route_cells
    ]

    controlled = []
    for key, state in sorted((getattr(world, "cell_state", None) or {}).items()):
        cell = (getattr(world, "hex_grid", None) or {}).get(key)
        if cell is not None and cell.controller_country_id == country_id:
            controlled.append(state)
    data["cell_summary"] = {
        "cell_count": len(controlled),
        "population": sum(int(state.population) for state in controlled),
        "facility_count": sum(len(state.facilities) for state in controlled),
    }
    return data


# ──────────────────────────────────────────────── WorldState 快速投影 ─────

def project_state(world: WorldState, viewpoint: Viewpoint, country_id: str | None) -> dict:
    """GET /state 投影 — 返回前端所需的结构化快照视图."""
    sim = world.simulation.model_dump()

    # Countries
    countries_out: dict[str, Any] = {}
    for cid, c in world.countries.items():
        cd = c.model_dump()
        if viewpoint == Viewpoint.COUNTRY_VIEW and country_id and cid != country_id:
            # 他国：精确兵力用档位替代
            cd["manpower_available"] = _unit_band(c.manpower_available / max(1.0, c.manpower_total if hasattr(c, "manpower_total") and c.manpower_total else 100000))
            cd["manpower_mobilized"] = _unit_band(c.manpower_mobilized / max(1.0, c.manpower_available or 1))
            cd["treasury"] = "隐藏"
            cd["_country_view_redacted"] = True
        countries_out[cid] = cd

    # Regions — always show all
    regions_out = {rid: r.model_dump() for rid, r in world.regions.items()}

    # Wars
    wars_out: dict[str, Any] = {}
    for wid, w in world.wars.items():
        wd = w.model_dump()
        if viewpoint == Viewpoint.COUNTRY_VIEW and country_id:
            # Remove war_score_by_country for non-participants in COUNTRY_VIEW
            if country_id not in w.attackers and country_id not in w.defenders:
                wd["war_score_by_country"] = {}
        wars_out[wid] = wd

    # Fronts
    fronts_out = {
        fid: clip_front(f, viewpoint, country_id)
        for fid, f in world.fronts.items()
    }

    # 六边形格（v1.18）：键为 "q,r"，与 WorldState.hex_grid 一致。
    # 旧快照没有 hex_grid 时为空字典，前端自动回落到地区级渲染。
    cells = list(world.hex_grid.values())
    garrison_baseline = max(
        1, int(sum(int(c.garrison or 0) for c in cells) / max(1, len(cells)))
    )
    hex_grid_out = {
        key: project_hex_cell(cell, viewpoint, country_id, garrison_baseline)
        for key, cell in world.hex_grid.items()
    }
    if getattr(world, "ruleset_id", ""):
        rs = court_ruleset(world)
        lexicon = dict(getattr(rs, "lexicon", None) or {})
        for key, projected in hex_grid_out.items():
            state = (getattr(world, "cell_state", None) or {}).get(key)
            cell = world.hex_grid.get(key)
            may_see = (
                viewpoint == Viewpoint.GOD_VIEW
                or country_id is not None
                and cell is not None
                and cell.controller_country_id == country_id
            )
            if state is None or not may_see:
                continue
            projected["civ"] = {
                "base_yields": state.base_yields.model_dump(mode="json"),
                "resource": state.resource.value if state.resource is not None else None,
                "facility_slots": int(state.facility_slots),
                "facilities": [facility.value for facility in state.facilities],
                "facility_terms": [
                    _term_projection(facility_key(facility), lexicon)
                    for facility in state.facilities
                ],
                "population": int(state.population),
                "unrest": float(state.unrest),
            }

    if getattr(world, "ruleset_id", ""):
        for cid, cd in countries_out.items():
            full = viewpoint == Viewpoint.GOD_VIEW or cid == country_id
            civ = project_country_civ(world, cid, full=full)
            if civ is not None:
                cd["civ"] = civ

    goal_results = list(
        (getattr(world, "reign_goal_results", None) or {}).values()
    )
    if viewpoint == Viewpoint.COUNTRY_VIEW:
        goal_results = [
            result for result in goal_results if result.country_id == country_id
        ]
    goal_results.sort(key=lambda result: result.country_id)

    clamp_events = [
        event
        for event in (getattr(world, "modifier_clamp_events", None) or [])
        if int(event.turn) == int(world.simulation.current_turn)
    ]
    if viewpoint == Viewpoint.COUNTRY_VIEW:
        scope_token = f"COUNTRY:{country_id}" if country_id else ""
        clamp_events = [
            event
            for event in clamp_events
            if not any(part.startswith("COUNTRY:") for part in event.scope_path)
            or scope_token in event.scope_path
        ]
    clamp_events.sort(key=lambda event: event.event_id)

    return {
        "simulation": sim,
        "countries": countries_out,
        "regions": regions_out,
        "wars": wars_out,
        "fronts": fronts_out,
        "hex_grid": hex_grid_out,
        "reign_goal_results": [
            result.model_dump(mode="json") for result in goal_results
        ],
        "modifier_clamp_events": [
            event.model_dump(mode="json") for event in clamp_events
        ],
        "viewpoint": viewpoint.value,
    }


__all__ = [
    "_unit_band",
    "country_bands",
    "clip_front",
    "visible_front_countries",
    "_magnitude_band",
    "confidence_to_interval",
    "filter_event_visible",
    "project_battle",
    "redact_raw_battle",
    "project_hex_cell",
    "project_country_civ",
    "project_state",
]


# ─────────────────────────────────── §12.2 / §14.1 朝议玩家安全投影 ──────────

COURT_REDACTED_DEVIATION_FIELDS: tuple[str, ...] = ("rng_seed", "rng_roll")
"""阳奉阴违记录里不得上桌的内部随机值（§14.1）。

种子与骰子点数仍然落库、仍然可从诊断接口取用，只是不进玩家接口：
否则玩家可以反推下一回合的阳奉阴违是否会触发，提前看穿骰子。
"""


COURT_REDACTED_REPLACEMENT_FIELDS: tuple[str, ...] = ("trust_after_reset",)
"""人事更替记录里不得上桌的内部信任真值（§11.2 / §14.1）。

换人后新任的信任被重置为一个内部浮点；它仍然落库、仍可从诊断接口取用，
但绝不能进玩家接口，否则玩家可绕过 court-state「只给档位」的口径读到真值。
"""


def _trust_band(value: float) -> str:
    """把信任真值压成模糊档（与席位提示词用同一套词表）。"""
    return normalized_band(max(0.0, min(1.0, float(value))))


def _trust_direction(before: float, after: float) -> str:
    """信任变化方向词。"""
    if after > before:
        return "上升"
    if after < before:
        return "下降"
    return "持平"


def project_trust_readback(readback: Optional[TrustReadback]) -> Optional[dict[str, Any]]:
    """把一条信任回读投影为玩家安全形式（§10.2）。

    §10.2 要求回读至少说清楚「原预测、结论、证据事件、信任前后值」，
    同时**不得展示内部概率阈值或执念真值**。这里把「前后值」给成档位 + 方向：
    玩家看得到「偏低 → 中等，上升」，但拿不到可反推阈值的小数。
    原始浮点仍完整保存在纪要 payload 与诊断接口里，审计不丢失。

    Args:
        readback: 一条回读；为 ``None`` 时直接返回 ``None``。

    Returns:
        可直接 JSON 序列化的 dict，或 ``None``。
    """
    if readback is None:
        return None
    return {
        "seat": readback.seat.value,
        "turn": readback.turn,
        "prediction_id": readback.prediction_id,
        "status": readback.status.value,
        "evidence_event_ids": list(readback.evidence_event_ids),
        "trust_before_band": _trust_band(readback.trust_before),
        "trust_after_band": _trust_band(readback.trust_after),
        "trust_direction": _trust_direction(
            readback.trust_before, readback.trust_after
        ),
        "summary": readback.summary,
    }


def project_court_minute(minute: CourtMinute) -> dict[str, Any]:
    """把一份朝议纪要投影为玩家接口载荷（§12.1 固定五段 / §12.2）。

    以 ``model_dump(mode="json")`` 为底，保证五段结构与 DTO 永远同步；
    在此基础上只做两件事：

    1. 剔掉阳奉阴违的内部随机值（見 :data:`COURT_REDACTED_DEVIATION_FIELDS`）。
    2. 把回读里的信任浮点换成档位，与 ``court-state`` 口径一致。

    另附送 ``advisory_line_texts``（第二段的人读行），免得前端重写一遍
    「未知项不能写成 0」的规则。

    Args:
        minute: 已落库的纪要。

    Returns:
        可直接 JSON 序列化的 dict。
    """
    data: dict[str, Any] = minute.model_dump(mode="json")
    for deviation in data.get("deviations", []):
        for field in COURT_REDACTED_DEVIATION_FIELDS:
            deviation.pop(field, None)
    for replacement in data.get("replacements", []):
        for field in COURT_REDACTED_REPLACEMENT_FIELDS:
            replacement.pop(field, None)
    data["readbacks"] = [project_trust_readback(r) for r in minute.readbacks]
    data["advisory_line_texts"] = advisory_line_texts(minute.advisory_lines)
    return data


def project_court_state(court_state: CourtState) -> dict[str, Any]:
    """把一国朝廷状态投影为玩家接口载荷（§14.1）。

    §14.1 把可返回项写死为四样：**在任姓名、席位、信任档位、任期**，再加上一回读。
    因此这里采用**白名单**而非黑名单：逐字段手写，新增内部字段不会自动泄露。
    被故意排除的：执念键与执念强度、信念权重、候补池、未决预测、私有记忆、
    信任浮点真值（§17.3 把「court-state 泄露内部信息」列为默认世界不得开启朝廷的阻塞项）。

    Args:
        court_state: 一国的朝廷状态。

    Returns:
        可直接 JSON 序列化的 dict。
    """
    seats: list[dict[str, Any]] = []
    for seat in COURT_SEAT_ORDER:
        seat_state = court_state.seats.get(seat)
        if seat_state is None:
            continue
        seats.append({
            "seat": seat.value,
            "incumbent_name": seat_state.incumbent.display_name,
            "trust_band": _trust_band(seat_state.trust),
            "tenure_turns": seat_state.tenure_turns,
            "last_readback": project_trust_readback(seat_state.last_readback),
        })
    return {
        "country_id": court_state.country_id,
        "schema_version": court_state.schema_version,
        "seats": seats,
    }
