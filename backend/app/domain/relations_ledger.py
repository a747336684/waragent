"""机制 15：承诺、世仇与恩义历史账（Agent B 独占）。

历史账不产生外交数值效果。公开毁约的唯一机械后果，是为毁约国排入下一回合
消费的一条 ``DeferredDomesticEffect``。条目只衰减与读取时归档，永不删除。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.civ import pair_key as country_pair_key
from app.domain.court import CourtSeat
from app.domain.enums import ProposalStatus, TreatyType
from app.domain.court_ruleset import court_ruleset
from app.domain.execution import DeferredDomesticEffect
from app.domain.ruleset import RulesetError, per_turn

if TYPE_CHECKING:
    from app.domain.world import WorldState


class LedgerKind(str, Enum):
    PROMISE = "PROMISE"
    GRUDGE = "GRUDGE"
    GRATITUDE = "GRATITUDE"


class PromiseFulfillmentType(str, Enum):
    AGREEMENT_ACTIVE = "AGREEMENT_ACTIVE"
    WAR_PARTICIPATION = "WAR_PARTICIPATION"
    TREASURY_AT_LEAST = "TREASURY_AT_LEAST"


class PromiseFulfillment(BaseModel):
    """D-219 唯一接受的结构化履约条件。自由文本绝不进入本模型。"""

    model_config = ConfigDict(extra="forbid", frozen=True)
    type: PromiseFulfillmentType
    target_id: str = ""
    value: float | None = None

    @model_validator(mode="after")
    def _condition_shape(self) -> "PromiseFulfillment":
        if self.type is PromiseFulfillmentType.AGREEMENT_ACTIVE:
            if self.target_id and self.target_id not in {item.value for item in TreatyType}:
                raise ValueError("AGREEMENT_ACTIVE target_id must be a TreatyType or empty")
            if self.value is not None:
                raise ValueError("AGREEMENT_ACTIVE does not accept value")
        elif self.type is PromiseFulfillmentType.WAR_PARTICIPATION:
            if not self.target_id:
                raise ValueError("WAR_PARTICIPATION requires target_id=war_id")
            if self.value is not None:
                raise ValueError("WAR_PARTICIPATION does not accept value")
        elif self.type is PromiseFulfillmentType.TREASURY_AT_LEAST:
            if self.value is None or float(self.value) < 0.0:
                raise ValueError("TREASURY_AT_LEAST requires a non-negative value")
            if self.target_id:
                raise ValueError("TREASURY_AT_LEAST does not accept target_id")
        return self


class PromiseTerms(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    due_turn: int = Field(ge=0)
    summary: str = Field(min_length=1, max_length=400)
    fulfillment: PromiseFulfillment


class LedgerEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    # A1 兼容字段。
    kind: LedgerKind
    turn: int = Field(default=0, ge=0)
    weight: float = 0.0
    cause: str = ""
    note: str = ""
    fulfilled: bool = False

    # B4 正式字段。
    entry_id: str = ""
    pair_key: str = ""
    from_country_id: str = ""
    to_country_id: str = ""
    opened_turn: int = Field(default=0, ge=0)
    due_turn: int | None = Field(default=None, ge=0)
    settled_turn: int | None = Field(default=None, ge=0)
    summary: str = ""

    @model_validator(mode="after")
    def _valid(self) -> "LedgerEntry":
        formal = bool(self.entry_id or self.pair_key or self.from_country_id or self.to_country_id)
        if formal:
            if not all((self.entry_id, self.pair_key, self.from_country_id, self.to_country_id)):
                raise ValueError("formal ledger entry requires id, pair_key, from and to")
            if self.from_country_id == self.to_country_id:
                raise ValueError("ledger entry cannot point to itself")
            expected = country_pair_key(self.from_country_id, self.to_country_id)
            if self.pair_key != expected:
                raise ValueError(f"ledger entry pair_key {self.pair_key!r} != {expected!r}")
            if self.turn != self.opened_turn:
                raise ValueError("turn and opened_turn must match")
        if self.kind is LedgerKind.PROMISE and self.due_turn is None:
            raise ValueError("PROMISE requires due_turn")
        if self.due_turn is not None and self.due_turn < self.opened_turn:
            raise ValueError("due_turn must be >= opened_turn")
        if self.settled_turn is not None and self.settled_turn < self.opened_turn:
            raise ValueError("settled_turn must be >= opened_turn")
        return self


class RelationLedger(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)
    pair_key: str = ""
    entries: list[LedgerEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _pairs_match(self) -> "RelationLedger":
        if self.entries and not self.pair_key:
            raise ValueError("non-empty relation ledger requires pair_key")
        for entry in self.entries:
            if entry.pair_key != self.pair_key:
                raise ValueError(
                    f"entry {entry.entry_id!r} pair_key {entry.pair_key!r} "
                    f"!= container {self.pair_key!r}"
                )
        return self


WARN_RULESET_UNPRICED = "LEDGER_RULESET_UNPRICED"
WARN_ENTRY_THRESHOLD = "LEDGER_ENTRY_THRESHOLD_EXCEEDED"
_ALLOWED_CAUSES = ("BETRAYAL", "RESCUE", "CONQUEST", "GIFT")
_FORBIDDEN_MODIFIERS = frozenset({"STABILITY_DRIFT", "DIPLOMATIC_ACCEPTANCE"})


@dataclass(frozen=True)
class LedgerRules:
    grudge_decay_per_year: float | None = None
    gratitude_decay_per_year: float | None = None
    archive_threshold: float | None = None
    entry_warning_threshold: int | None = None
    foreign_entries_max: int | None = None
    cause_weights: tuple[tuple[str, float | None], ...] = ()
    broken_promise_grudge_weight: float | None = None
    broken_promise_stability_cost: float | None = None
    kept_promise_gratitude_weight: float | None = None
    warnings: tuple[str, ...] = ()

    def cause_weight(self, cause: str) -> float | None:
        return dict(self.cause_weights).get(str(cause or ""))

    def decay_for(self, kind: LedgerKind) -> float | None:
        if kind is LedgerKind.GRUDGE:
            return self.grudge_decay_per_year
        if kind is LedgerKind.GRATITUDE:
            return self.gratitude_decay_per_year
        return None

    @property
    def breach_priced(self) -> bool:
        return self.broken_promise_grudge_weight is not None and self.broken_promise_stability_cost is not None


def _mapping(raw: object, where: str, errors: list[str]) -> Mapping[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        errors.append(f"ledger.yaml: {where} must be a mapping")
        return {}
    return raw


def _number(raw: object, where: str, errors: list[str], *, high: float | None = None) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        errors.append(f"ledger.yaml: {where} must be a number or null")
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        errors.append(f"ledger.yaml: {where} must be a number or null")
        return None
    if value < 0.0 or (high is not None and value > high):
        errors.append(f"ledger.yaml: {where} is out of range")
    return value


def _optional_int(raw: object, where: str, errors: list[str]) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        errors.append(f"ledger.yaml: {where} must be a non-negative integer or null")
        return None
    return int(raw)


def _walk_strings(raw: object):
    if isinstance(raw, Mapping):
        for key, value in raw.items():
            yield str(key)
            yield from _walk_strings(value)
    elif isinstance(raw, (list, tuple)):
        for value in raw:
            yield from _walk_strings(value)
    elif isinstance(raw, str):
        yield raw


def parse_ledger_rules(raw: object) -> LedgerRules:
    errors: list[str] = []
    root = _mapping(raw, "root", errors)
    allowed = {
        "decay_per_year", "archive_threshold", "entry_warning_threshold",
        "foreign_entries_max", "cause_weights", "broken_promise", "kept_promise",
    }
    for key in root:
        if key not in allowed:
            errors.append(f"ledger.yaml: unknown top-level key {key!r}")
    for token in _walk_strings(root):
        if token in _FORBIDDEN_MODIFIERS:
            errors.append(f"ledger.yaml must not declare unwired kind {token!r}")

    decay = _mapping(root.get("decay_per_year"), "decay_per_year", errors)
    causes = _mapping(root.get("cause_weights"), "cause_weights", errors)
    broken = _mapping(root.get("broken_promise"), "broken_promise", errors)
    kept = _mapping(root.get("kept_promise"), "kept_promise", errors)
    for key in decay:
        if key not in {"GRUDGE", "GRATITUDE"}:
            errors.append(f"ledger.yaml: unknown decay kind {key!r}")
    for key in causes:
        if key not in _ALLOWED_CAUSES:
            errors.append(f"ledger.yaml: unknown cause weight {key!r}")
    for key in broken:
        if key not in {"grudge_weight", "stability_cost"}:
            errors.append(f"ledger.yaml: unknown broken_promise key {key!r}")
    for key in kept:
        if key != "gratitude_weight":
            errors.append(f"ledger.yaml: unknown kept_promise key {key!r}")

    gd = _number(decay.get("GRUDGE"), "decay_per_year.GRUDGE", errors, high=1.0)
    ad = _number(decay.get("GRATITUDE"), "decay_per_year.GRATITUDE", errors, high=1.0)
    archive = _number(root.get("archive_threshold"), "archive_threshold", errors)
    threshold = _optional_int(root.get("entry_warning_threshold"), "entry_warning_threshold", errors)
    foreign_max = _optional_int(root.get("foreign_entries_max"), "foreign_entries_max", errors)
    cause_weights = tuple(
        (cause, _number(causes.get(cause), f"cause_weights.{cause}", errors))
        for cause in _ALLOWED_CAUSES
    )
    broken_weight = _number(broken.get("grudge_weight"), "broken_promise.grudge_weight", errors)
    broken_stability = _number(
        broken.get("stability_cost"), "broken_promise.stability_cost", errors, high=1.0
    )
    kept_weight = _number(kept.get("gratitude_weight"), "kept_promise.gratitude_weight", errors)
    if errors:
        raise RulesetError(errors)
    values = (
        gd, ad, archive, threshold, foreign_max, *(v for _, v in cause_weights),
        broken_weight, broken_stability, kept_weight,
    )
    warnings = () if all(v is not None for v in values) else (WARN_RULESET_UNPRICED,)
    return LedgerRules(
        grudge_decay_per_year=gd,
        gratitude_decay_per_year=ad,
        archive_threshold=archive,
        entry_warning_threshold=threshold,
        foreign_entries_max=foreign_max,
        cause_weights=cause_weights,
        broken_promise_grudge_weight=broken_weight,
        broken_promise_stability_cost=broken_stability,
        kept_promise_gratitude_weight=kept_weight,
        warnings=warnings,
    )


def normalize_proposal_terms(
    terms: object, *, opened_turn: int
) -> tuple[dict[str, object], str]:
    """规范化 accepted schema；无/坏 promise 只剔除该键，不从文本推断。"""
    clean = dict(terms) if isinstance(terms, Mapping) else {}
    raw = clean.get("promise")
    if raw is None:
        return clean, ""
    try:
        promise = PromiseTerms.model_validate(raw)
        if int(promise.due_turn) < int(opened_turn):
            raise ValueError("promise due_turn precedes acceptance")
    except (TypeError, ValueError):
        clean.pop("promise", None)
        return clean, "INVALID_PROMISE_TERMS"
    clean["promise"] = promise.model_dump(
        mode="json", exclude_none=True, exclude_defaults=True
    )
    return clean, ""


def derive_proposal_promise_entry_id(proposal_id: str, recipient: str) -> str:
    return hashlib.sha256(
        f"proposal-promise|{proposal_id}|{recipient}".encode("utf-8")
    ).hexdigest()


_RULES_CACHE: dict[str, LedgerRules | None] = {}


def clear_ledger_rules_cache() -> None:
    _RULES_CACHE.clear()


def ledger_rules(world: "WorldState") -> LedgerRules | None:
    ruleset_id = str(getattr(world, "ruleset_id", "") or "")
    if not ruleset_id:
        return None
    if ruleset_id not in _RULES_CACHE:
        pack = court_ruleset(world)
        _RULES_CACHE[ruleset_id] = parse_ledger_rules(pack.ledger) if pack is not None else None
    return _RULES_CACHE[ruleset_id]


def derive_ledger_entry_id(pair: str, kind: LedgerKind | str, opened_turn: int, cause: str, sequence: int) -> str:
    raw = "|".join([str(pair), LedgerKind(kind).value, str(int(opened_turn)), str(cause or ""), str(int(sequence))])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def derive_broken_promise_effect_id(entry_id: str, turn: int) -> str:
    return hashlib.sha256(f"{entry_id}|BROKEN_PROMISE|{int(turn)}".encode("utf-8")).hexdigest()


def relation_ledger(world: "WorldState", a: str, b: str, *, create: bool = False) -> RelationLedger | None:
    pair = country_pair_key(a, b)
    table = getattr(world, "relation_ledger", None)
    if table is None:
        if not create:
            return None
        table = {}
        setattr(world, "relation_ledger", table)
    ledger = table.get(pair)
    if ledger is None and create:
        ledger = RelationLedger(pair_key=pair)
        table[pair] = ledger
    return ledger


def append_ledger_entry(
    world: "WorldState", *, kind: LedgerKind, from_country_id: str, to_country_id: str,
    opened_turn: int, weight: float, cause: str = "", summary: str = "",
    due_turn: int | None = None, sequence: int | None = None, note: str | None = None,
    entry_id: str | None = None,
) -> LedgerEntry:
    ledger = relation_ledger(world, from_country_id, to_country_id, create=True)
    assert ledger is not None
    if sequence is None:
        sequence = sum(1 for e in ledger.entries if e.opened_turn == int(opened_turn))
    entry_id = entry_id or derive_ledger_entry_id(
        ledger.pair_key, kind, opened_turn, cause, sequence
    )
    if any(e.entry_id == entry_id for e in ledger.entries):
        raise ValueError(f"duplicate ledger entry id {entry_id}")
    entry = LedgerEntry(
        kind=kind, turn=int(opened_turn), opened_turn=int(opened_turn), due_turn=due_turn,
        weight=float(weight), cause=str(cause or ""),
        note=str(summary if note is None else note), summary=str(summary or ""),
        entry_id=entry_id, pair_key=ledger.pair_key,
        from_country_id=str(from_country_id), to_country_id=str(to_country_id),
    )
    ledger.entries.append(entry)
    return entry


def open_promise_from_accepted_proposal(
    world: "WorldState", proposal, recipient: str, *, turn: int
) -> LedgerEntry | None:
    """每个 ``proposal_id + recipient`` 至多派生一笔 PROMISE（D-219）。"""
    status = getattr(proposal, "status", None)
    if status is not ProposalStatus.ACCEPTED or recipient not in proposal.recipients:
        return None
    normalized, error = normalize_proposal_terms(proposal.terms, opened_turn=int(turn))
    proposal.terms = normalized
    raw = normalized.get("promise")
    if error or not isinstance(raw, Mapping):
        return None
    promise = PromiseTerms.model_validate(raw)
    entry_id = derive_proposal_promise_entry_id(proposal.id, recipient)
    ledger = relation_ledger(world, proposal.sender, recipient, create=True)
    assert ledger is not None
    existing = next((e for e in ledger.entries if e.entry_id == entry_id), None)
    if existing is not None:
        return existing
    condition_json = json.dumps(
        promise.fulfillment.model_dump(
            mode="json", exclude_none=True, exclude_defaults=True
        ),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return append_ledger_entry(
        world,
        kind=LedgerKind.PROMISE,
        from_country_id=proposal.sender,
        to_country_id=recipient,
        opened_turn=int(turn),
        due_turn=int(promise.due_turn),
        weight=1.0,
        cause=f"proposal:{proposal.id}",
        summary=promise.summary,
        note=condition_json,
        entry_id=entry_id,
    )


def _promise_condition_met(world: "WorldState", promise: LedgerEntry, turn: int) -> bool:
    try:
        condition = PromiseFulfillment.model_validate(json.loads(promise.note))
    except (TypeError, ValueError, json.JSONDecodeError):
        return False
    if condition.type is PromiseFulfillmentType.AGREEMENT_ACTIVE:
        wanted = condition.target_id
        for agreement in (getattr(world, "agreements", None) or {}).values():
            if not agreement.active:
                continue
            if agreement.end_turn is not None and int(agreement.end_turn) < int(turn):
                continue
            if not {promise.from_country_id, promise.to_country_id}.issubset(
                set(agreement.parties)
            ):
                continue
            if wanted and agreement.type.value != wanted:
                continue
            return True
        return False
    if condition.type is PromiseFulfillmentType.WAR_PARTICIPATION:
        war = (getattr(world, "wars", None) or {}).get(condition.target_id)
        return war is not None and promise.from_country_id in {
            *war.attackers, *war.defenders
        }
    if condition.type is PromiseFulfillmentType.TREASURY_AT_LEAST:
        country = (getattr(world, "countries", None) or {}).get(
            promise.from_country_id
        )
        return country is not None and float(country.treasury) >= float(condition.value or 0.0)
    return False


def mark_fulfilled_promises(world: "WorldState", turn: int) -> tuple[str, ...]:
    """AFTERMATH 先机械判履约，再交给 ``settle_due_promises`` 结清。"""
    fulfilled: list[str] = []
    for _, ledger in sorted((getattr(world, "relation_ledger", None) or {}).items()):
        for promise in sorted(ledger.entries, key=lambda item: item.entry_id):
            if (
                promise.kind is not LedgerKind.PROMISE
                or promise.settled_turn is not None
                or promise.fulfilled
            ):
                continue
            if _promise_condition_met(world, promise, int(turn)):
                mark_promise_fulfilled(promise, turn=int(turn))
                fulfilled.append(promise.entry_id)
    return tuple(fulfilled)


def mark_promise_fulfilled(entry: LedgerEntry, *, turn: int) -> None:
    if entry.kind is not LedgerKind.PROMISE:
        raise ValueError("only PROMISE can be fulfilled")
    if int(turn) < entry.opened_turn:
        raise ValueError("fulfilment turn precedes opened_turn")
    entry.fulfilled = True


def is_archived(entry: LedgerEntry, rules: LedgerRules | None) -> bool:
    if entry.kind is LedgerKind.PROMISE and entry.settled_turn is None:
        return False
    threshold = None if rules is None else rules.archive_threshold
    return threshold is not None and float(entry.weight) < float(threshold)


def active_entries(world: "WorldState", country_id: str, rules: LedgerRules | None = None) -> tuple[LedgerEntry, ...]:
    out: list[LedgerEntry] = []
    for _, ledger in sorted((getattr(world, "relation_ledger", None) or {}).items()):
        out.extend(
            e for e in ledger.entries
            if country_id in {e.from_country_id, e.to_country_id} and not is_archived(e, rules)
        )
    return tuple(out)


def decay_relation_ledgers(world: "WorldState", turn: int, rules: LedgerRules | None = None) -> tuple[str, ...]:
    rules = rules if rules is not None else ledger_rules(world)
    if rules is None:
        return ()
    table = getattr(world, "relation_ledger", None) or {}
    for _, ledger in sorted(table.items()):
        for entry in ledger.entries:
            if entry.opened_turn >= int(turn):
                continue
            annual = rules.decay_for(entry.kind)
            if annual is None:
                continue
            fraction = max(0.0, min(1.0, per_turn(float(annual), world)))
            entry.weight = max(0.0, round(float(entry.weight) * (1.0 - fraction), 12))
    warnings: list[str] = []
    threshold = rules.entry_warning_threshold
    if threshold is not None:
        for pair, ledger in sorted(table.items()):
            if len(ledger.entries) > threshold:
                warnings.append(f"{WARN_ENTRY_THRESHOLD}:{pair}:{len(ledger.entries)}:{threshold}")
    return tuple(warnings)


@dataclass(frozen=True)
class PromiseSettlement:
    promise_entry_id: str
    broken: bool
    country_id: str
    counterparty_id: str
    derived_entry_id: str = ""
    effect_id: str = ""


def _existing_derivative(ledger: RelationLedger, *, marker: str, kind: LedgerKind) -> LedgerEntry | None:
    return next((e for e in ledger.entries if e.kind is kind and e.note == marker), None)


def settle_due_promises(world: "WorldState", turn: int, rules: LedgerRules | None = None) -> tuple[PromiseSettlement, ...]:
    rules = rules if rules is not None else ledger_rules(world)
    if rules is None:
        return ()
    outcomes: list[PromiseSettlement] = []
    table = getattr(world, "relation_ledger", None) or {}
    for _, ledger in sorted(table.items()):
        promises = sorted(
            (e for e in tuple(ledger.entries) if e.kind is LedgerKind.PROMISE and e.settled_turn is None),
            key=lambda e: (e.due_turn if e.due_turn is not None else 10**18, e.entry_id),
        )
        for promise in promises:
            marker = f"promise:{promise.entry_id}"
            if promise.fulfilled:
                weight = rules.kept_promise_gratitude_weight
                if weight is None:
                    continue
                derived = _existing_derivative(ledger, marker=marker, kind=LedgerKind.GRATITUDE)
                if derived is None:
                    derived = append_ledger_entry(
                        world, kind=LedgerKind.GRATITUDE,
                        from_country_id=promise.to_country_id,
                        to_country_id=promise.from_country_id,
                        opened_turn=int(turn), weight=weight, cause="KEPT_PROMISE",
                        summary=f"{promise.to_country_id} 记 {promise.from_country_id} 守诺之恩",
                        note=marker,
                    )
                promise.settled_turn = int(turn)
                promise.weight = 0.0
                outcomes.append(PromiseSettlement(
                    promise.entry_id, False, promise.from_country_id,
                    promise.to_country_id, derived.entry_id,
                ))
                continue
            if promise.due_turn is None or int(turn) <= int(promise.due_turn):
                continue
            if not rules.breach_priced:
                continue
            derived = _existing_derivative(ledger, marker=marker, kind=LedgerKind.GRUDGE)
            if derived is None:
                derived = append_ledger_entry(
                    world, kind=LedgerKind.GRUDGE,
                    from_country_id=promise.to_country_id,
                    to_country_id=promise.from_country_id,
                    opened_turn=int(turn),
                    weight=float(rules.broken_promise_grudge_weight or 0.0),
                    cause="BROKEN_PROMISE",
                    summary=f"{promise.to_country_id} 记 {promise.from_country_id} 毁诺之怨",
                    note=marker,
                )
            promise.settled_turn = int(turn)
            promise.weight = 0.0
            effect_id = derive_broken_promise_effect_id(promise.entry_id, int(turn))
            effects = getattr(world, "deferred_domestic_effects", None)
            if effects is None:
                effects = []
                setattr(world, "deferred_domestic_effects", effects)
            if not any(e.effect_id == effect_id for e in effects):
                effects.append(DeferredDomesticEffect(
                    effect_id=effect_id,
                    country_id=promise.from_country_id,
                    apply_on_turn=int(turn) + 1,
                    shortfall_manpower=0,
                    stability_cost=float(rules.broken_promise_stability_cost or 0.0),
                    source_seat=CourtSeat.FOREIGN_MINISTER,
                    reason_code="BROKEN_PROMISE",
                ))
            outcomes.append(PromiseSettlement(
                promise.entry_id, True, promise.from_country_id,
                promise.to_country_id, derived.entry_id, effect_id,
            ))
    return tuple(outcomes)


__all__ = [
    "LedgerEntry", "LedgerKind", "LedgerRules", "PromiseFulfillment",
    "PromiseFulfillmentType", "PromiseSettlement", "PromiseTerms", "RelationLedger",
    "WARN_ENTRY_THRESHOLD", "WARN_RULESET_UNPRICED", "active_entries",
    "append_ledger_entry", "clear_ledger_rules_cache", "decay_relation_ledgers",
    "derive_broken_promise_effect_id", "derive_ledger_entry_id",
    "derive_proposal_promise_entry_id", "is_archived",
    "ledger_rules", "mark_fulfilled_promises", "mark_promise_fulfilled",
    "normalize_proposal_terms", "open_promise_from_accepted_proposal", "parse_ledger_rules",
    "relation_ledger", "settle_due_promises",
]
