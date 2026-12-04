"""裁断归一器单测（施工步骤 5 / §5.5）：去重、冲突、缺席、截断、旧块兼容。"""
from __future__ import annotations

import pytest

from app.agents.court_ruling_normalizer import (
    RULING_REASON_MAX_CHARS,
    WARN_HOLD_DOWNGRADED,
    WARN_MISSING_REASON,
    WARN_NO_RULING_FIELDS,
    CourtRulingNormalizer,
    has_ruling_metadata,
    normalize_court_ruling,
    truncate_ruling_reason,
)
from app.agents.response_parser import parse
from app.domain.court import MINISTER_SEATS, CourtSeat, RulingDisposition

LEGACY = "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>"
ALL_THREE = "FINANCE_MINISTER ｜ FOREIGN_MINISTER ｜ INTERIOR_MINISTER"


def _block(adopted: str, rejected: str, reason: str = "定策") -> str:
    return (
        "<DECISION>\n"
        "MAIN_ACTION: HOLD\n"
        "PUBLIC_MESSAGE: 安民\n"
        f"ADOPTED_FROM: {adopted}\n"
        f"REJECTED: {rejected}\n"
        f"RULING_REASON: {reason}\n"
        "</DECISION>"
    )


def _ruling(adopted: str, rejected: str, reason: str = "定策"):
    return normalize_court_ruling(parse(_block(adopted, rejected, reason)))


def test_clean_ruling_has_no_warnings():
    r = _ruling("WAR_MINISTER", ALL_THREE)
    assert r.disposition_of(CourtSeat.WAR_MINISTER) is RulingDisposition.ADOPTED
    assert r.disposition_of(CourtSeat.FINANCE_MINISTER) is RulingDisposition.REJECTED
    assert r.reason == "定策"
    assert r.normalization_warnings == []


def test_dispositions_cover_exactly_the_four_ministers():
    r = _ruling("WAR_MINISTER", "FINANCE_MINISTER")
    assert set(r.dispositions) == set(MINISTER_SEATS)
    assert CourtSeat.MONARCH not in r.dispositions


def test_missing_seat_becomes_unstated_and_warns():
    r = _ruling("WAR_MINISTER", "NONE")
    assert r.disposition_of(CourtSeat.FOREIGN_MINISTER) is RulingDisposition.UNSTATED
    assert r.normalization_warnings == [
        "UNSTATED:FINANCE_MINISTER",
        "UNSTATED:FOREIGN_MINISTER",
        "UNSTATED:INTERIOR_MINISTER",
    ]


def test_seat_on_both_lines_becomes_unstated():
    r = _ruling("WAR_MINISTER ｜ FINANCE_MINISTER", ALL_THREE)
    assert r.disposition_of(CourtSeat.FINANCE_MINISTER) is RulingDisposition.UNSTATED
    assert r.disposition_of(CourtSeat.WAR_MINISTER) is RulingDisposition.ADOPTED
    assert r.normalization_warnings == ["CONFLICT:FINANCE_MINISTER"]


def test_duplicates_and_monarch_are_warned_not_fatal():
    r = _ruling("WAR_MINISTER ｜ WAR_MINISTER ｜ MONARCH", "FINANCE_MINISTER")
    assert r.disposition_of(CourtSeat.WAR_MINISTER) is RulingDisposition.ADOPTED
    assert "DUPLICATE:ADOPTED_FROM:WAR_MINISTER" in r.normalization_warnings
    assert "MONARCH_NOT_A_SUBJECT:ADOPTED_FROM" in r.normalization_warnings
    assert CourtSeat.MONARCH not in r.dispositions


def test_all_none_yields_all_unstated():
    r = _ruling("NONE", "NONE")
    assert set(r.dispositions.values()) == {RulingDisposition.UNSTATED}


def test_unknown_token_is_warned_but_survivable():
    r = _ruling("!!!乱码", "FINANCE_MINISTER")
    assert "UNKNOWN_SEAT:ADOPTED_FROM:!!!乱码" in r.normalization_warnings
    assert r.disposition_of(CourtSeat.FINANCE_MINISTER) is RulingDisposition.REJECTED


def test_legacy_block_has_no_ruling_metadata():
    p = parse(LEGACY)
    assert has_ruling_metadata(p) is False
    r = normalize_court_ruling(p)
    assert r.normalization_warnings[0] == WARN_NO_RULING_FIELDS
    assert set(r.dispositions.values()) == {RulingDisposition.UNSTATED}


def test_missing_reason_is_warned():
    r = _ruling("WAR_MINISTER", ALL_THREE, "")
    assert WARN_MISSING_REASON in r.normalization_warnings


def test_official_reason_kept_whole_only_summary_is_cut():
    r = _ruling("WAR_MINISTER", ALL_THREE, "長" * 300)
    assert len(r.reason) == 300
    assert f"TRUNCATED:RULING_REASON:300->{RULING_REASON_MAX_CHARS}" in r.normalization_warnings
    summary, truncated = CourtRulingNormalizer().summary_reason(r)
    assert truncated is True
    assert len(summary) == RULING_REASON_MAX_CHARS


def test_short_reason_is_untouched():
    text, truncated = truncate_ruling_reason("短")
    assert text == "短"
    assert truncated is False


def test_extra_warnings_are_appended_last():
    p = parse(_block("WAR_MINISTER", ALL_THREE))
    r = normalize_court_ruling(p, extra_warnings=(WARN_HOLD_DOWNGRADED,))
    assert r.normalization_warnings[-1] == WARN_HOLD_DOWNGRADED


def test_cn_aliases_and_extra_separators():
    r = _ruling("军务 、 财政", "外务；内政")
    assert r.disposition_of(CourtSeat.WAR_MINISTER) is RulingDisposition.ADOPTED
    assert r.disposition_of(CourtSeat.FINANCE_MINISTER) is RulingDisposition.ADOPTED
    assert r.disposition_of(CourtSeat.FOREIGN_MINISTER) is RulingDisposition.REJECTED
    assert r.normalization_warnings == []


def test_truncate_ruling_reason_rejects_non_positive_limit():
    with pytest.raises(ValueError):
        truncate_ruling_reason("x", max_chars=0)


def test_normalize_rejects_none_parsed():
    with pytest.raises(ValueError):
        normalize_court_ruling(None)


def test_per_seat_partial_is_preserved_without_binary_collapse():
    parsed = parse(
        """<DECISION>
MAIN_ACTION: HOLD
WAR_MINISTER: PARTIAL
FINANCE_MINISTER: ADOPTED
FOREIGN_MINISTER: REJECTED
INTERIOR_MINISTER: ADOPTED
RULING_REASON: 军务动员比例下调，试探行动取消
</DECISION>"""
    )
    ruling = normalize_court_ruling(parsed)
    assert ruling.disposition_of(CourtSeat.WAR_MINISTER) is RulingDisposition.PARTIAL
    assert ruling.disposition_of(CourtSeat.FINANCE_MINISTER) is RulingDisposition.ADOPTED
    assert ruling.disposition_of(CourtSeat.FOREIGN_MINISTER) is RulingDisposition.REJECTED
    assert ruling.normalization_warnings == []


def test_invalid_direct_status_becomes_unstated_and_warns():
    parsed = parse(
        """<DECISION>
MAIN_ACTION: HOLD
WAR_MINISTER: SOMETIMES
FINANCE_MINISTER: ADOPTED
FOREIGN_MINISTER: ADOPTED
INTERIOR_MINISTER: ADOPTED
RULING_REASON: 定策
</DECISION>"""
    )
    ruling = normalize_court_ruling(parsed)
    assert ruling.disposition_of(CourtSeat.WAR_MINISTER) is RulingDisposition.UNSTATED
    assert "INVALID_DISPOSITION:WAR_MINISTER:SOMETIMES" in ruling.normalization_warnings
    assert "UNSTATED:WAR_MINISTER" in ruling.normalization_warnings
