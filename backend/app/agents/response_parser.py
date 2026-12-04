"""<DECISION> 块提取与归一（施工步骤 5 / §11.24 / §11.27）。

宽松解析：取最后一个完整 <DECISION> 块，字段大小写与行序容错，块外解释忽略。
不报错（除无块）；任何可疑字段交给 validator 定位并返回错误码。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from app.domain.court import CourtSeat, RulingDisposition

# 有限白名单别名——不做模糊匹配。
_MILITARY_ALIASES = {
    "ATTACK": "ASSAULT",
    "STRIKE": "ASSAULT",
    "OFFENSIVE": "ASSAULT",
    "DEFEND": "HOLD",
    "STAND": "HOLD",
    "STANDBY": "HOLD",
    "RETREAT": "WITHDRAW",
    "PULL_BACK": "WITHDRAW",
    "SCOUT": "RECON",
    "RECONNAISSANCE": "RECON",
    "RAID": "RAID_SUPPLY",
    "SUPPLY_RAID": "RAID_SUPPLY",
    "REINFORCE": "REINFORCE_FRONT",
    "MOVE": "REINFORCE_FRONT",
    "FORTIFICATION": "FORTIFY",
    "BUILD_FORT": "FORTIFY",
    "CONSCRIPT": "MOBILIZE",
    "DRAFT": "MOBILIZE",
}
_DIPLOMATIC_ALIASES = {
    "ALLIANCE": "PROPOSE_ALLIANCE",
    "PROPOSE_ALLY": "PROPOSE_ALLIANCE",
    "NON_AGGRESSION": "PROPOSE_NON_AGGRESSION",
    "NAP": "PROPOSE_NON_AGGRESSION",
    "TRADE": "PROPOSE_TRADE",
    "MESSAGE": "SEND_PUBLIC_MESSAGE",
    "PUBLIC_MESSAGE": "SEND_PUBLIC_MESSAGE",
    "SECRET_MESSAGE": "SEND_SECRET_MESSAGE",
    "WAR": "DECLARE_WAR",
    "PEACE": "PROPOSE_PEACE",
    "OFFER_PEACE": "PROPOSE_PEACE",
    "BREAK": "BREAK_TREATY",
    "ACCEPT": "ACCEPT_PROPOSAL",
    "REJECT": "REJECT_PROPOSAL",
    "CALL_ALLIES": "CALL_TO_ARMS",
}

_SEAT_ALIASES: dict[str, CourtSeat] = {
    "WAR_MINISTER": CourtSeat.WAR_MINISTER,
    "WAR": CourtSeat.WAR_MINISTER,
    "FINANCE_MINISTER": CourtSeat.FINANCE_MINISTER,
    "FINANCE": CourtSeat.FINANCE_MINISTER,
    "FOREIGN_MINISTER": CourtSeat.FOREIGN_MINISTER,
    "FOREIGN": CourtSeat.FOREIGN_MINISTER,
    "INTERIOR_MINISTER": CourtSeat.INTERIOR_MINISTER,
    "INTERIOR": CourtSeat.INTERIOR_MINISTER,
    "MONARCH": CourtSeat.MONARCH,
}

_SEAT_CN_ALIASES: dict[str, CourtSeat] = {
    "\u519b\u52a1": CourtSeat.WAR_MINISTER,
    "\u519b\u52a1\u5927\u81e3": CourtSeat.WAR_MINISTER,
    "\u8d22\u653f": CourtSeat.FINANCE_MINISTER,
    "\u8d22\u653f\u5927\u81e3": CourtSeat.FINANCE_MINISTER,
    "\u5916\u52a1": CourtSeat.FOREIGN_MINISTER,
    "\u5916\u52a1\u5927\u81e3": CourtSeat.FOREIGN_MINISTER,
    "\u5185\u653f": CourtSeat.INTERIOR_MINISTER,
    "\u5185\u653f\u5927\u81e3": CourtSeat.INTERIOR_MINISTER,
    "\u541b\u4e3b": CourtSeat.MONARCH,
}

_SEAT_SPLIT_RE = re.compile(r"[|\uff5c,\uff0c\u3001;\uff1b/]+")

_BLOCK_RE = re.compile(
    r"<\s*DECISION\s*>(.*?)<\s*/\s*DECISION\s*>", re.IGNORECASE | re.DOTALL
)
_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_ \-]*?)\s*[:\uff1a]\s*(.*)$")

_FIELD_KEYS = {
    "ASSESSMENT",
    "STRATEGIC_GOAL",
    "MAIN_ACTION",
    "TARGET",
    "PARAMETERS",
    # v1.35：主军事动作从 1 个扩展到最多 3 个。第 1 个仍允许不带编号的旧字段，也兼容 _1 后缀。
    "MAIN_ACTION_1",
    "TARGET_1",
    "PARAMETERS_1",
    "MAIN_ACTION_2",
    "TARGET_2",
    "PARAMETERS_2",
    "MAIN_ACTION_3",
    "TARGET_3",
    "PARAMETERS_3",
    "DIPLOMATIC_ACTION_1",
    "DIPLOMATIC_ACTION_2",
    "PUBLIC_MESSAGE",
    # v2.0 (5.5): legacy ruling metadata rows appended after PUBLIC_MESSAGE.
    "ADOPTED_FROM",
    "REJECTED",
    # v2.1: precise per-seat disposition rows.  Legacy rows remain accepted.
    "WAR_MINISTER",
    "FINANCE_MINISTER",
    "FOREIGN_MINISTER",
    "INTERIOR_MINISTER",
    "RULING_REASON",
}

RULING_SEAT_FIELD_KEYS = frozenset(
    {
        "WAR_MINISTER",
        "FINANCE_MINISTER",
        "FOREIGN_MINISTER",
        "INTERIOR_MINISTER",
    }
)
RULING_FIELD_KEYS = frozenset(
    {"ADOPTED_FROM", "REJECTED", "RULING_REASON"} | RULING_SEAT_FIELD_KEYS
)


class NoDecisionBlock(Exception):
    """完整 <DECISION> 块缺失时抛出（契约 3.3.2 ResponseParser.parse errors）。"""


@dataclass
class DiplomaticIntent:
    action: str
    target: Optional[str]
    content: str
    raw: str


@dataclass
class MainActionIntent:
    """v1.35：单个主军事动作槽位（最多 3 个）。"""

    action: str
    action_raw: str
    target: Optional[str]
    commitment: Optional[float]
    commitment_raw: Optional[str]


@dataclass
class ParsedDecision:
    assessment: str = ""
    strategic_goal: str = ""
    main_action: str = ""
    main_action_raw: str = ""
    target: Optional[str] = None
    commitment: Optional[float] = None
    commitment_raw: Optional[str] = None
    diplomatic: list[DiplomaticIntent] = field(default_factory=list)
    public_message: Optional[str] = None
    fields_present: set = field(default_factory=set)
    block_text: str = ""
    # v1.35：最多 3 个主军事动作槽位（按出现顺序，未出现的槽位不会进入这个列表）。
    main_actions: list["MainActionIntent"] = field(default_factory=list)
    # v2.0 (5.5): monarch ruling metadata. Pure bypass -- action_validator never
    # reads these, so a corrupted trio cannot disturb the legacy 16 error codes.
    adopted_from: list[CourtSeat] = field(default_factory=list)
    rejected: list[CourtSeat] = field(default_factory=list)
    ruling_dispositions: dict[CourtSeat, RulingDisposition] = field(default_factory=dict)
    ruling_reason: Optional[str] = None
    ruling_unknown_tokens: list[str] = field(default_factory=list)
    ruling_invalid_dispositions: list[str] = field(default_factory=list)


def _extract_last_block(text: str) -> str:
    matches = list(_BLOCK_RE.finditer(text or ""))
    if not matches:
        raise NoDecisionBlock("响应中没有完整的 <DECISION> 块")
    return matches[-1].group(1).strip()


def _normalize_key(key: str) -> str:
    return re.sub(r"\s+", "_", key.strip()).upper()


def _normalize_none(value: str) -> Optional[str]:
    v = (value or "").strip()
    if v == "" or v.upper() in {"NONE", "NULL", "N/A"} or v == "无":
        return None
    return v


def _normalize_military_action(raw: str) -> str:
    v = re.sub(r"[\s\-]+", "_", (raw or "").strip()).upper()
    return _MILITARY_ALIASES.get(v, v)


def _normalize_diplomatic_action(raw: str) -> str:
    v = re.sub(r"[\s\-]+", "_", (raw or "").strip()).upper()
    if v == "":
        return "NONE"
    return _DIPLOMATIC_ALIASES.get(v, v)


def _parse_commitment(raw: Optional[str]) -> tuple[Optional[float], Optional[str]]:
    if raw is None:
        return None, None
    s = raw.strip()
    if not s:
        return None, None
    m = re.search(r"commitment\s*[=:\uff1a]\s*([^\s,;]+)", s, re.IGNORECASE)
    token = m.group(1) if m else s.split()[0]
    if token.upper() in {"NONE", "NULL", "N/A"} or token == "无":
        return None, s
    is_percent = token.endswith("%")
    if is_percent:
        token = token[:-1]
    try:
        v = float(token)
    except ValueError:
        return None, s
    if is_percent:
        v = v / 100.0
    return v, s


def _split_diplomatic_line(raw: str) -> DiplomaticIntent:
    parts = [p.strip() for p in (raw or "").split("|")]
    while len(parts) < 3:
        parts.append("")
    action_raw = parts[0]
    action = _normalize_diplomatic_action(action_raw)
    if action_raw == "" or action == "NONE":
        return DiplomaticIntent(action="NONE", target=None, content="", raw=raw or "")
    target = _normalize_none(parts[1])
    content = " | ".join(parts[2:]).strip()
    return DiplomaticIntent(action=action, target=target, content=content, raw=raw or "")


def _parse_seat_list(
    raw: str, field_name: str, unknown_out: list[str]
) -> list[CourtSeat]:
    text = (raw or "").strip()
    if _normalize_none(text) is None:
        return []
    seats: list[CourtSeat] = []
    for token in _SEAT_SPLIT_RE.split(text):
        stripped = token.strip()
        if not stripped:
            continue
        key = re.sub(r"[\s\-]+", "_", stripped).upper()
        seat = _SEAT_ALIASES.get(key)
        if seat is None:
            seat = _SEAT_CN_ALIASES.get(stripped)
        if seat is None:
            unknown_out.append(f"{field_name}:{stripped}")
            continue
        seats.append(seat)
    return seats


def _parse_ruling_disposition(
    raw: str, seat: CourtSeat, invalid_out: list[str]
) -> Optional[RulingDisposition]:
    """Parse one per-seat ADOPTED/PARTIAL/REJECTED value without guessing."""
    text = _normalize_none(raw)
    if text is None:
        return None
    token = re.sub(r"[\s\-]+", "_", text).upper()
    try:
        disposition = RulingDisposition(token)
    except ValueError:
        invalid_out.append(f"{seat.value}:{text}")
        return None
    if disposition not in (
        RulingDisposition.ADOPTED,
        RulingDisposition.PARTIAL,
        RulingDisposition.REJECTED,
    ):
        invalid_out.append(f"{seat.value}:{text}")
        return None
    return disposition


def parse(text: str) -> ParsedDecision:
    """宽松解析最后一个 <DECISION> 块；块外文字与未知字段均忽略。"""
    block = _extract_last_block(text)
    parsed = ParsedDecision(block_text=block)
    buffers: dict[str, list[str]] = {}
    order: list[str] = []
    current_key: Optional[str] = None
    for line in block.splitlines():
        m = _LINE_RE.match(line)
        if m:
            key = _normalize_key(m.group(1))
            if key in _FIELD_KEYS:
                current_key = key
                buffers.setdefault(key, []).append(m.group(2))
                if key not in order:
                    order.append(key)
                continue
        if current_key is not None:
            buffers[current_key].append(line)
    parsed.fields_present = set(buffers.keys())

    def _get(key: str) -> str:
        return "\n".join(buffers.get(key, [])).strip()

    parsed.assessment = _get("ASSESSMENT")
    parsed.strategic_goal = _get("STRATEGIC_GOAL")

    # v1.35：最多 3 个主军事动作槽位。第 1 槽优先读不带编号字段（向后兼容），
    # 若不带编号字段未出现但 _1 字段存在则读 _1；第 2/3 槽只读带编号字段。
    def _slot(index: int) -> Optional["MainActionIntent"]:
        if index == 1:
            if "MAIN_ACTION" in parsed.fields_present:
                action_key, target_key, params_key = "MAIN_ACTION", "TARGET", "PARAMETERS"
            elif "MAIN_ACTION_1" in parsed.fields_present:
                action_key, target_key, params_key = "MAIN_ACTION_1", "TARGET_1", "PARAMETERS_1"
            else:
                return None
        else:
            action_key = f"MAIN_ACTION_{index}"
            target_key = f"TARGET_{index}"
            params_key = f"PARAMETERS_{index}"
            if action_key not in parsed.fields_present:
                return None
        action_raw = _get(action_key)
        action = _normalize_military_action(action_raw) if action_raw else ""
        target = (
            _normalize_none(_get(target_key)) if target_key in parsed.fields_present else None
        )
        cv, cr = _parse_commitment(
            _get(params_key) if params_key in parsed.fields_present else None
        )
        return MainActionIntent(
            action=action,
            action_raw=action_raw,
            target=target,
            commitment=cv,
            commitment_raw=cr,
        )

    for _i in (1, 2, 3):
        _slot_result = _slot(_i)
        if _slot_result is None:
            continue
        # v1.35.2：提示词明确允许第 2/3 组主军事动作填 NONE 表示“本回合不用”，
        # 这里必须把空槽位直接丢弃；否则它会带着 action="NONE" 进入校验器，
        # 被当成非法动作报 UNKNOWN_ACTION，白白触发一次格式抢救。
        # 第 1 组不在此过滤：它是必填项，填 NONE 就是真的出错，应由校验器报错。
        if _i > 1 and _slot_result.action in ("", "NONE"):
            continue
        parsed.main_actions.append(_slot_result)

    # 向后兼容字段：始终指向第 1 槽，旧调用方（如直接读 parsed.main_action）仍可工作。
    if parsed.main_actions:
        _first = parsed.main_actions[0]
        parsed.main_action = _first.action
        parsed.main_action_raw = _first.action_raw
        parsed.target = _first.target
        parsed.commitment = _first.commitment
        parsed.commitment_raw = _first.commitment_raw

    for k in ("DIPLOMATIC_ACTION_1", "DIPLOMATIC_ACTION_2"):
        if k in parsed.fields_present:
            parsed.diplomatic.append(_split_diplomatic_line(_get(k)))
    if "PUBLIC_MESSAGE" in parsed.fields_present:
        parsed.public_message = _normalize_none(_get("PUBLIC_MESSAGE"))
    if "ADOPTED_FROM" in parsed.fields_present:
        parsed.adopted_from = _parse_seat_list(
            _get("ADOPTED_FROM"), "ADOPTED_FROM", parsed.ruling_unknown_tokens
        )
    if "REJECTED" in parsed.fields_present:
        parsed.rejected = _parse_seat_list(
            _get("REJECTED"), "REJECTED", parsed.ruling_unknown_tokens
        )
    for seat in (
        CourtSeat.WAR_MINISTER,
        CourtSeat.FINANCE_MINISTER,
        CourtSeat.FOREIGN_MINISTER,
        CourtSeat.INTERIOR_MINISTER,
    ):
        if seat.value not in parsed.fields_present:
            continue
        disposition = _parse_ruling_disposition(
            _get(seat.value), seat, parsed.ruling_invalid_dispositions
        )
        if disposition is not None:
            parsed.ruling_dispositions[seat] = disposition
    if "RULING_REASON" in parsed.fields_present:
        parsed.ruling_reason = _normalize_none(_get("RULING_REASON"))
    return parsed


__all__ = [
    "RULING_FIELD_KEYS",
    "RULING_SEAT_FIELD_KEYS",
    "parse",
    "ParsedDecision",
    "DiplomaticIntent",
    "MainActionIntent",
    "NoDecisionBlock",
]
