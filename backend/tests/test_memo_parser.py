"""大臣奏报宽松解析器的测试（施工文档 §5.1 / §16.1）。

重点验证容错边界：块标签大小写、全角符号、全角数字、跨行续写、
块外解释文字、未知字段、多块取最后一块。
"""
from app.agents.memo_parser import (
    CIV_MEMO_FIELDS_BY_SEAT,
    KNOWN_MEMO_FIELDS,
    MEMO_CONTRACT_VERSION,
    MEMO_FIELDS_BY_SEAT,
    memo_fields_for,
    NoMemoBlock,
    extract_last_block,
    normalize_digits,
    normalize_key,
    normalize_none,
    normalize_separators,
    parse,
    parse_seat,
    seat_of,
    split_segments,
)
from app.domain.court import CourtSeat

WAR_MEMO = """<MEMO>
SEAT: WAR_MINISTER
STANCE: 北线可破
ASSESSMENT: 敌军工事薄弱
PROPOSED_ACTION_1: ASSAULT
TARGET_1: R_NORTH
PARAMETERS_1: commitment=0.45
PROPOSED_ACTION_2: NONE
TARGET_2: NONE
PARAMETERS_2: NONE
PROPOSED_ACTION_3: NONE
TARGET_3: NONE
PARAMETERS_3: NONE
BUDGET_REQUEST: gold=1600 | manpower=3000
URGENCY: 4
RISK_IF_IGNORED: 错过窗口
TO_MONARCH: 请准北伐
</MEMO>"""


def test_contract_version_is_one():
    assert MEMO_CONTRACT_VERSION == 1


def test_war_field_order_matches_prompt_appendix():
    assert MEMO_FIELDS_BY_SEAT[CourtSeat.WAR_MINISTER] == (
        "SEAT",
        "STANCE",
        "ASSESSMENT",
        "PROPOSED_ACTION_1",
        "TARGET_1",
        "PARAMETERS_1",
        "PROPOSED_ACTION_2",
        "TARGET_2",
        "PARAMETERS_2",
        "PROPOSED_ACTION_3",
        "TARGET_3",
        "PARAMETERS_3",
        "BUDGET_REQUEST",
        "URGENCY",
        "RISK_IF_IGNORED",
        "TO_MONARCH",
    )


def test_monarch_has_no_memo_contract():
    assert CourtSeat.MONARCH not in MEMO_FIELDS_BY_SEAT
    assert len(MEMO_FIELDS_BY_SEAT) == 4


def test_known_fields_is_union_of_all_seats():
    # D-160：字段表拆成兼容局 / 文明局两张，``KNOWN_MEMO_FIELDS`` 是两张的**并集**，
    # 否则文明局的三行会被解析器当成未知字段丢掉。
    union = set()
    for fields in MEMO_FIELDS_BY_SEAT.values():
        union |= set(fields)
    for fields in CIV_MEMO_FIELDS_BY_SEAT.values():
        union |= set(fields)
    assert union == set(KNOWN_MEMO_FIELDS)


def test_memo_fields_for_switches_on_civ_flag():
    for seat, fields in MEMO_FIELDS_BY_SEAT.items():
        assert memo_fields_for(seat) == fields
        assert memo_fields_for(seat, civ_enabled=False) == fields
    interior = CourtSeat.INTERIOR_MINISTER
    civ_fields = memo_fields_for(interior, civ_enabled=True)
    assert len(memo_fields_for(interior)) == 10
    assert len(civ_fields) == 13
    assert civ_fields[:4] == memo_fields_for(interior)[:4]
    for name in ("BUDGET_REQUEST", "PROPOSED_WORKS", "RESEARCH_FOCUS"):
        assert name in civ_fields
        assert name not in memo_fields_for(interior) or name == "BUDGET_REQUEST"
    # 文明层不改其余三席：开关开了也一模一样。
    for seat in MEMO_FIELDS_BY_SEAT:
        if seat is interior:
            continue
        assert memo_fields_for(seat, civ_enabled=True) == MEMO_FIELDS_BY_SEAT[seat]


def test_parse_full_war_memo():
    parsed = parse(WAR_MEMO)
    assert parsed.get("SEAT") == "WAR_MINISTER"
    assert parsed.get("PROPOSED_ACTION_1") == "ASSAULT"
    assert parsed.get("TARGET_1") == "R_NORTH"
    assert parsed.has("BUDGET_REQUEST")
    assert seat_of(parsed) is CourtSeat.WAR_MINISTER


def test_parse_seat_shortcut():
    assert parse_seat(WAR_MEMO) is CourtSeat.WAR_MINISTER


def test_no_block_raises():
    raised = False
    try:
        parse("\u81e3\u4ee5\u4e3a\u4e0d\u53ef\u3002\u6ca1\u6709\u4efb\u4f55\u5757\u3002")
    except NoMemoBlock:
        raised = True
    assert raised


def test_unclosed_block_raises():
    raised = False
    try:
        extract_last_block("<MEMO>\nSEAT: WAR_MINISTER")
    except NoMemoBlock:
        raised = True
    assert raised


def test_last_block_wins():
    text = (
        "<MEMO>\nSEAT: WAR_MINISTER\nSTANCE: \u65e7\n</MEMO>\n"
        "\u81e3\u53c8\u60f3\u4e86\u60f3\u3002\n"
        "<MEMO>\nSEAT: WAR_MINISTER\nSTANCE: \u65b0\n</MEMO>"
    )
    assert parse(text).get("STANCE") == "\u65b0"


def test_prose_outside_block_is_ignored():
    text = "\u5148\u8bf4\u4e24\u53e5\u3002\n" + WAR_MEMO + "\n\u4ee5\u4e0a\u3002"
    parsed = parse(text)
    assert parsed.get("TO_MONARCH") == "\u8bf7\u51c6\u5317\u4f10"


def test_lowercase_tag_and_field_names():
    text = "<memo>\nseat: war_minister\nproposed-action 1: PROBE\n</memo>"
    parsed = parse(text)
    assert parsed.get("SEAT") == "war_minister"
    assert parsed.get("PROPOSED_ACTION_1") == "PROBE"
    assert seat_of(parsed) is CourtSeat.WAR_MINISTER


def test_fullwidth_colon_accepted():
    parsed = parse("<MEMO>\nURGENCY\uff1a4\n</MEMO>")
    assert parsed.get("URGENCY") == "4"


def test_unknown_fields_are_dropped_and_break_continuation():
    text = (
        "<MEMO>\nSTANCE: \u4fdd\u5b88\n"
        "SECRET_PLAN: \u4e0d\u8be5\u5b58\u5728\n"
        "\u8fd9\u884c\u4e0d\u5f97\u7c98\u5230 STANCE \u4e0a\n</MEMO>"
    )
    parsed = parse(text)
    assert parsed.get("STANCE") == "\u4fdd\u5b88"
    assert not parsed.has("SECRET_PLAN")


def test_multiline_field_continuation():
    text = "<MEMO>\nASSESSMENT: \u7b2c\u4e00\u884c\n\u7b2c\u4e8c\u884c\n</MEMO>"
    assert parse(text).get("ASSESSMENT") == "\u7b2c\u4e00\u884c\n\u7b2c\u4e8c\u884c"


def test_normalize_key():
    assert normalize_key(" proposed-action 1 ") == "PROPOSED_ACTION_1"


def test_normalize_none_tokens():
    assert normalize_none("NONE") is None
    assert normalize_none("N/A") is None
    assert normalize_none("\u65e0") is None
    assert normalize_none("\uff08\u65e0\uff09") is None
    assert normalize_none("ASSAULT") == "ASSAULT"


def test_normalize_digits_fullwidth():
    assert normalize_digits("\uff11\uff16\uff10\uff10") == "1600"


def test_normalize_separators_fullwidth_pipe():
    assert "|" in normalize_separators("a\uff5cb")


def test_split_segments_mixed_width():
    assert split_segments("gold\uff1d1600 \uff5c manpower=3000") == [
        "gold=1600",
        "manpower=3000",
    ]


def test_split_segments_empty():
    assert split_segments("") == []
    assert split_segments(None) == []


def test_seat_of_returns_none_for_monarch():
    parsed = parse("<MEMO>\nSEAT: MONARCH\n</MEMO>")
    assert seat_of(parsed) is None


def test_seat_of_returns_none_when_missing():
    assert seat_of(parse("<MEMO>\nSTANCE: \u4fdd\u5b88\n</MEMO>")) is None
