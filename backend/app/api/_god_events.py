
"""God event injection helpers (Step 9 § 3.3.1 POST /events/inject).

Pure-Python logic; no FastAPI import.  Keeps all business rules testable
without a running server.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from app.domain.enums import GodEventTemplate


# ---- magnitude preset tiers (per §9.5 assumption: low/medium/high only) ----
_MAGNITUDE_TIERS: dict[str, tuple[str, ...]] = {
    "low": ("轻微",),
    "medium": ("中等",),
    "high": ("严重",),
}

_TEMPLATE_EFFECTS: dict[GodEventTemplate, dict[str, Any]] = {
    GodEventTemplate.FOOD_SHORTAGE: {
        "description": "粮食不足：目标国食物库存下一回合减少",
        "fields": {"food_stock": {"low": -200, "medium": -500, "high": -1200}},
    },
    GodEventTemplate.FISCAL_AID: {
        "description": "财政援助：目标国国库增加",
        "fields": {"treasury": {"low": 300, "medium": 700, "high": 1500}},
    },
    GodEventTemplate.RESOURCE_DISCOVERY: {
        "description": "资源发现：目标国工业能力下一回合提升",
        "fields": {"industry": {"low": 0.03, "medium": 0.07, "high": 0.15}},
    },
    GodEventTemplate.BORDER_INCIDENT: {
        "description": "边境冲突：目标国外交信誉下降",
        "fields": {"diplomatic_reputation": {"low": -0.03, "medium": -0.07, "high": -0.12}},
    },
    GodEventTemplate.NATURAL_DISASTER: {
        "description": "自然灾害：目标国稳定度与粮食库存下降",
        "fields": {
            "stability": {"low": -0.04, "medium": -0.08, "high": -0.15},
            "food_stock": {"low": -150, "medium": -400, "high": -900},
        },
    },
    GodEventTemplate.INTEL_LEAK: {
        "description": "情报泄露：目标国国内稳定度下降（情报失控引发恐慌）",
        "fields": {"stability": {"low": -0.04, "medium": -0.10, "high": -0.18}},
    },
    GodEventTemplate.STABILITY_SHOCK: {
        "description": "稳定度冲击：目标国稳定度下降",
        "fields": {"stability": {"low": -0.05, "medium": -0.10, "high": -0.20}},
    },
}


def build_god_event_preview(
    template: GodEventTemplate,
    target_ids: list[str],
    magnitude: str,
    scheduled_turn: int,
) -> dict[str, Any]:
    """Build the preview payload for a god event injection request.

    Returns dict with keys: template, target_ids, magnitude, scheduled_turn,
    effects (list of human-readable impact descriptions).
    """
    if magnitude not in ("low", "medium", "high"):
        raise ValueError(f"magnitude must be one of low/medium/high, got {magnitude!r}")
    if template not in _TEMPLATE_EFFECTS:
        raise KeyError(f"unknown template {template!r}")

    effects_info = _TEMPLATE_EFFECTS[template]
    effects: list[str] = []
    for field, tier_map in effects_info["fields"].items():
        delta = tier_map.get(magnitude, 0)
        sign = "+" if delta > 0 else ""
        effects.append(f"{field}: {sign}{delta} (per target)")

    return {
        "template": template.value,
        "target_ids": target_ids,
        "magnitude": magnitude,
        "scheduled_turn": scheduled_turn,
        "description": effects_info["description"],
        "effects": effects,
    }


def save_god_event(
    tx: sqlite3.Connection,
    sim_id: str,
    template: str,
    target_ids: list[str],
    magnitude: str,
    scheduled_turn: int,
) -> None:
    """Persist a confirmed god event into the god_event_queue table."""
    import json
    now = datetime.now(timezone.utc).isoformat()
    tx.execute(
        "INSERT INTO god_event_queue "
        "(simulation_id, template, target_ids_json, magnitude, scheduled_turn, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (sim_id, template, json.dumps(target_ids), magnitude, scheduled_turn, now),
    )


def peek_god_events(tx: sqlite3.Connection, sim_id: str, turn: int) -> list[dict]:
    """Read (but do not consume) the deterministic queue for a turn.

    The turn orchestrator uses this in its short read transaction so LLM
    decisions see the same scheduled shocks that Stage C will later apply.
    """
    import json

    rows = tx.execute(
        "SELECT id, template, target_ids_json, magnitude FROM god_event_queue "
        "WHERE simulation_id = ? AND scheduled_turn = ? ORDER BY id",
        (sim_id, turn),
    ).fetchall()
    return [
        {
            "template": row["template"],
            "target_ids": json.loads(row["target_ids_json"]),
            "magnitude": row["magnitude"],
        }
        for row in rows
    ]


def pop_god_events(tx: sqlite3.Connection, sim_id: str, turn: int) -> list[dict]:
    """Retrieve and delete god events scheduled for the given turn."""
    import json
    rows = tx.execute(
        "SELECT id, template, target_ids_json, magnitude FROM god_event_queue "
        "WHERE simulation_id = ? AND scheduled_turn = ? ORDER BY id",
        (sim_id, turn),
    ).fetchall()
    if not rows:
        return []
    ids = [row["id"] for row in rows]
    placeholders = ",".join("?" for _ in ids)
    tx.execute(f"DELETE FROM god_event_queue WHERE id IN ({placeholders})", ids)
    return [
        {
            "template": row["template"],
            "target_ids": json.loads(row["target_ids_json"]),
            "magnitude": row["magnitude"],
        }
        for row in rows
    ]




def apply_god_events(events, world_countries):
    log = []
    for ev in events:
        template_name = ev.get("template", "")
        magnitude = ev.get("magnitude", "medium")
        target_ids = ev.get("target_ids", [])
        try:
            from app.domain.enums import GodEventTemplate
            template = GodEventTemplate(template_name)
        except ValueError:
            log.append(f"unknown god event template: {template_name!r}")
            continue
        if template not in _TEMPLATE_EFFECTS:
            continue
        fields = _TEMPLATE_EFFECTS[template]["fields"]
        for cid in target_ids:
            if cid not in world_countries:
                continue
            country = world_countries[cid]
            for field, tier_map in fields.items():
                delta = tier_map.get(magnitude, 0)
                if delta == 0:
                    continue
                if field == "food_stock":
                    country.food_stock = max(0, int(country.food_stock) + int(delta))
                    log.append(f"{cid} food_stock {delta:+}")
                elif field == "treasury":
                    country.treasury = max(0, int(country.treasury) + int(delta))
                    log.append(f"{cid} treasury {delta:+}")
                elif field == "stability":
                    country.stability = max(0.0, min(1.0, float(country.stability) + float(delta)))
                    log.append(f"{cid} stability {delta:+.2f}")
                elif field == "diplomatic_reputation":
                    country.diplomatic_reputation = max(0.0, min(1.0, float(country.diplomatic_reputation) + float(delta)))
                    log.append(f"{cid} diplomatic_reputation {delta:+.2f}")
                elif field == "industry":
                    country.industry = max(0.0, min(1.0, float(country.industry) + float(delta)))
                    log.append(f"{cid} industry {delta:+.3f}")
    return log

__all__ = ["build_god_event_preview", "save_god_event", "peek_god_events",
           "pop_god_events", "apply_god_events", "GodEventTemplate", "_TEMPLATE_EFFECTS"]
