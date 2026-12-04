"""memory_bridge 单测（Step 12 补齐：事件 -> 回合记忆 橋接层）。

验证七种白名单事件类型均能命中模板并写入双方记忆，以及去重/过滤/非白名单忽略。
"""
from __future__ import annotations

from app.agents.memories import MemoryStore
from app.domain.enums import EventDomain, TurnPhase
from app.domain.events import DomainEvent, EventVisibility
from app.engine.memory_bridge import record_turn_memories

VALID = {"a", "b", "c"}


def _ev(seq, type_, numeric_impact=None, actor=None, subject=None) -> DomainEvent:
    return DomainEvent(
        simulation_id="s", turn=3, sequence=seq,
        phase=TurnPhase.DIPLOMACY, domain=EventDomain.DIPLOMACY,
        type=type_,
        actor_country_ids=actor or [], subject_ids=subject or [],
        description=type_,
        numeric_impact=numeric_impact or {},
        visibility=EventVisibility(mode="public"),
    )


def test_war_declared_writes_both_parties():
    store = MemoryStore()
    ev = _ev(1, "war.declared", {"attackers": ["a"], "defenders": ["b"], "casus_belli": "CB"})
    n = record_turn_memories(store, [ev], VALID)
    assert n == 2
    assert "a" in store.entries["a"][0].text
    assert "b" in store.entries["b"][0].text


def test_treaty_broken_writes_both_parties():
    store = MemoryStore()
    ev = _ev(1, "diplomacy.treaty_broken", {"parties": ["a", "b"], "type": "alliance"}, actor=["a"])
    n = record_turn_memories(store, [ev], VALID)
    assert n == 2
    assert store.entries["a"][0].weight == 5
    assert store.entries["b"][0].weight == 5


def test_treaty_signed_writes_both_parties():
    store = MemoryStore()
    ev = _ev(1, "diplomacy.treaty_signed", {"parties": ["a", "b"], "type": "trade"}, actor=["a"])
    n = record_turn_memories(store, [ev], VALID)
    assert n == 2


def test_call_to_arms_rejected_writes_both_parties():
    store = MemoryStore()
    ev = _ev(1, "diplomacy.call_to_arms_rejected", {"sender": "a", "recipient": "b"})
    n = record_turn_memories(store, [ev], VALID)
    assert n == 2


def test_call_to_arms_answered_writes_both_parties():
    store = MemoryStore()
    ev = _ev(1, "diplomacy.call_to_arms_answered", {"answerer": "a", "sender": "b"})
    n = record_turn_memories(store, [ev], VALID)
    assert n == 2


def test_region_control_changed_writes_both_controllers_and_ignores_region_id():
    store = MemoryStore()
    ev = _ev(1, "war.region_control_changed",
              {"region_id": "region_7", "old_controller": "a", "new_controller": "b"},
              subject=["region_7"])
    n = record_turn_memories(store, [ev], VALID)
    assert n == 2
    assert "region_7" in store.entries["a"][0].text
    assert "region_7" not in [cid for cid in store.entries.keys()]


def test_war_ended_writes_both_parties():
    store = MemoryStore()
    ev = _ev(1, "war.ended", {"payee": "a", "payer": "b"})
    n = record_turn_memories(store, [ev], VALID)
    assert n == 2


def test_non_whitelisted_event_is_ignored():
    store = MemoryStore()
    ev = _ev(1, "diplomacy.public_message", actor=["a"], subject=["b"])
    n = record_turn_memories(store, [ev], VALID)
    assert n == 0
    assert store.entries == {}


def test_duplicate_event_id_not_double_written():
    store = MemoryStore()
    ev = _ev(1, "war.declared", {"attackers": ["a"], "defenders": ["b"], "casus_belli": "CB"})
    n1 = record_turn_memories(store, [ev], VALID)
    n2 = record_turn_memories(store, [ev], VALID)
    assert n1 == 2
    assert n2 == 0  # 同一 source_event_id 不重复写入
    assert len(store.entries["a"]) == 1
    assert len(store.entries["b"]) == 1


def test_party_not_in_valid_country_ids_is_skipped():
    store = MemoryStore()
    # war_id 作为“国家”不在 valid_country_ids 中，不应被写入
    ev = _ev(1, "war.region_control_changed",
              {"region_id": "r1", "old_controller": "war_xyz", "new_controller": "a"})
    n = record_turn_memories(store, [ev], VALID)
    assert n == 1
    assert "war_xyz" not in store.entries
    assert "a" in store.entries


def test_written_memory_appears_in_top_for_decision():
    store = MemoryStore()
    ev = _ev(1, "war.declared", {"attackers": ["a"], "defenders": ["b"], "casus_belli": "CB"})
    record_turn_memories(store, [ev], VALID)
    top = store.top_for_decision("a")
    assert len(top) == 1
    assert top[0].weight == 5


# ---------------------------------------- Defect Q regression: memory text not truncated to 30 chars
def test_memory_text_not_truncated():
    """Defect Q regression: §11.23 memory entries must retain full template text.
    Prior bug: text was sliced to [:30], losing meaning for any template with
    real country names (all templates produce >30 chars).
    """
    store = MemoryStore()
    ev = _ev(1, "war.declared", {
        "attackers": ["LongCountryAlpha"],
        "defenders": ["LongCountryBeta"],
        "casus_belli": "占领边境地带",
    })
    record_turn_memories(store, [ev], {"LongCountryAlpha", "LongCountryBeta"})
    text_a = store.entries["LongCountryAlpha"][0].text
    text_b = store.entries["LongCountryBeta"][0].text
    # Full text must include both country names, not be chopped mid-name
    assert "LongCountryAlpha" in text_a, f"Truncated: {text_a!r}"
    assert "LongCountryBeta" in text_b, f"Truncated: {text_b!r}"
    assert len(text_a) > 30, f"Text suspiciously short: {text_a!r}"
