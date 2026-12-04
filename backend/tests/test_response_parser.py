"""Parser 单测（施工步骤 5）：块提取、字段容错、别名归一。"""
from __future__ import annotations

import pytest

from app.agents.response_parser import NoDecisionBlock, parse
from app.domain.court import CourtSeat, RulingDisposition

BASIC = """前言会忽略……
<DECISION>
ASSESSMENT: 邻国动员可疑，需保持警戒
STRATEGIC_GOAL: 加固边境
MAIN_ACTION: FORTIFY
TARGET: asteria_r1
PARAMETERS: commitment=NONE
DIPLOMATIC_ACTION_1: SEND_PUBLIC_MESSAGE | borea | 请求维持现状
DIPLOMATIC_ACTION_2: NONE
PUBLIC_MESSAGE: NONE
</DECISION>
后续解释被忽略
"""


def test_extract_last_block_when_multiple():
    text = (
        "<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>\n"
        "<decision>\nMAIN_ACTION: MOBILIZE\nTARGET: NONE\n</decision>"
    )
    p = parse(text)
    assert p.main_action == "MOBILIZE"


def test_basic_fields_and_diplomatic_split():
    p = parse(BASIC)
    assert p.main_action == "FORTIFY"
    assert p.target == "asteria_r1"
    assert p.commitment is None
    assert p.commitment_raw == "commitment=NONE"
    assert len(p.diplomatic) == 2
    assert p.diplomatic[0].action == "SEND_PUBLIC_MESSAGE"
    assert p.diplomatic[0].target == "borea"
    assert p.diplomatic[0].content == "请求维持现状"
    assert p.diplomatic[1].action == "NONE"
    assert p.public_message is None


def test_no_block_raises():
    with pytest.raises(NoDecisionBlock):
        parse("这是一段没有决策块的文本 <DECISION> unclosed")


def test_alias_normalization_military():
    for raw, expected in [("attack", "ASSAULT"), ("retreat", "WITHDRAW"), ("SCOUT", "RECON"), ("raid", "RAID_SUPPLY")]:
        p = parse(f"<DECISION>\nMAIN_ACTION: {raw}\n</DECISION>")
        assert p.main_action == expected, (raw, expected, p.main_action)


def test_commitment_parses_percent_and_float():
    p1 = parse("<DECISION>\nMAIN_ACTION: ASSAULT\nTARGET: r1\nPARAMETERS: commitment=30%\n</DECISION>")
    assert p1.commitment is not None and abs(p1.commitment - 0.30) < 1e-9
    p2 = parse("<DECISION>\nMAIN_ACTION: ASSAULT\nTARGET: r1\nPARAMETERS: commitment: 0.55\n</DECISION>")
    assert p2.commitment is not None and abs(p2.commitment - 0.55) < 1e-9


def test_case_insensitive_and_out_of_order_fields():
    text = (
        "<decision>\n"
        "target: asteria_capital\n"
        "main_action: fortify\n"
        "STRATEGIC_GOAL: 稳住首都\n"
        "ASSESSMENT: 谨慎\n"
        "parameters: commitment=none\n"
        "</decision>"
    )
    p = parse(text)
    assert p.main_action == "FORTIFY"
    assert p.target == "asteria_capital"
    assert p.strategic_goal == "稳住首都"
    assert p.assessment == "谨慎"


def test_diplomatic_none_and_alias():
    text = (
        "<DECISION>\n"
        "MAIN_ACTION: HOLD\n"
        "DIPLOMATIC_ACTION_1: alliance | borea | 邀请结盟\n"
        "DIPLOMATIC_ACTION_2: none | none | none\n"
        "</DECISION>"
    )
    p = parse(text)
    assert p.diplomatic[0].action == "PROPOSE_ALLIANCE"
    assert p.diplomatic[0].target == "borea"
    assert p.diplomatic[1].action == "NONE"


def test_unknown_action_left_uppercased_for_validator():
    p = parse("<DECISION>\nMAIN_ACTION: nuke_them_all\n</DECISION>")
    assert p.main_action == "NUKE_THEM_ALL"
    assert p.main_action_raw == "nuke_them_all"


def test_fullwidth_colon_and_extra_whitespace():
    p = parse("<DECISION>\nMAIN_ACTION：  HOLD   \nTARGET ：   NONE\n</DECISION>")
    assert p.main_action == "HOLD"
    assert p.target is None


RULED_BLOCK = """<DECISION>
MAIN_ACTION: HOLD
PUBLIC_MESSAGE: 安民告示
ADOPTED_FROM: WAR_MINISTER
REJECTED: FINANCE_MINISTER ｜ FOREIGN_MINISTER ｜ INTERIOR_MINISTER
RULING_REASON: 北线可破，先取要冲
</DECISION>"""


def test_ruling_rows_parsed_with_fullwidth_separator():
    p = parse(RULED_BLOCK)
    assert [s.value for s in p.adopted_from] == ["WAR_MINISTER"]
    assert [s.value for s in p.rejected] == [
        "FINANCE_MINISTER",
        "FOREIGN_MINISTER",
        "INTERIOR_MINISTER",
    ]
    assert p.ruling_reason == "北线可破，先取要冲"
    assert p.ruling_unknown_tokens == []


def test_ruling_rows_do_not_leak_into_public_message():
    p = parse(RULED_BLOCK)
    assert p.public_message == "安民告示"
    assert p.main_action == "HOLD"


def test_garbage_ruling_rows_keep_old_fields_intact():
    text = (
        "<DECISION>\nMAIN_ACTION: HOLD\nPUBLIC_MESSAGE: 安民告示\n"
        "ADOPTED_FROM: !!!乱码\nREJECTED: NONE\nRULING_REASON: NONE\n</DECISION>"
    )
    p = parse(text)
    assert p.main_action == "HOLD"
    assert p.public_message == "安民告示"
    assert p.adopted_from == []
    assert p.rejected == []
    assert p.ruling_reason is None
    assert p.ruling_unknown_tokens == ["ADOPTED_FROM:!!!乱码"]


def test_legacy_block_has_no_ruling_fields():
    p = parse("<DECISION>\nMAIN_ACTION: HOLD\n</DECISION>")
    assert p.adopted_from == []
    assert p.rejected == []
    assert p.ruling_reason is None
    assert not ({"ADOPTED_FROM", "REJECTED", "RULING_REASON"} & p.fields_present)


def test_seat_cn_aliases_and_extra_separators():
    text = (
        "<DECISION>\nMAIN_ACTION: HOLD\n"
        "ADOPTED_FROM: 军务 、 财政\nREJECTED: 外务；内政\nRULING_REASON: 定策\n</DECISION>"
    )
    p = parse(text)
    assert [s.value for s in p.adopted_from] == ["WAR_MINISTER", "FINANCE_MINISTER"]
    assert [s.value for s in p.rejected] == ["FOREIGN_MINISTER", "INTERIOR_MINISTER"]


def test_per_seat_ruling_rows_parse_partial_without_touching_actions():
    text = """<DECISION>
MAIN_ACTION: HOLD
PUBLIC_MESSAGE: 安民
WAR_MINISTER: PARTIAL
FINANCE_MINISTER: ADOPTED
FOREIGN_MINISTER: REJECTED
INTERIOR_MINISTER: ADOPTED
RULING_REASON: 军务削减动员并取消试探
</DECISION>"""
    p = parse(text)
    assert p.main_action == "HOLD"
    assert p.ruling_dispositions[CourtSeat.WAR_MINISTER] is RulingDisposition.PARTIAL
    assert p.ruling_dispositions[CourtSeat.FINANCE_MINISTER] is RulingDisposition.ADOPTED
    assert p.ruling_dispositions[CourtSeat.FOREIGN_MINISTER] is RulingDisposition.REJECTED
    assert p.ruling_invalid_dispositions == []


def test_invalid_per_seat_disposition_is_retained_as_warning_input():
    p = parse(
        "<DECISION>\nMAIN_ACTION: HOLD\nWAR_MINISTER: SOMETIMES\n"
        "RULING_REASON: 定策\n</DECISION>"
    )
    assert CourtSeat.WAR_MINISTER not in p.ruling_dispositions
    assert p.ruling_invalid_dispositions == ["WAR_MINISTER:SOMETIMES"]
