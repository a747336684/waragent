"""附录 A–E 提示端/解析端契约一致性回归。

覆盖 2026-08-08 真实运行暴露的系统性问题：提示词让模型写中文复合键，
验证器却只接受附录规定的英文 key= 形状；修复轮又没有重贴完整模板。
"""
from __future__ import annotations

from dataclasses import replace

from app.agents.memo_parser import MEMO_FIELDS_BY_SEAT, parse
from app.agents.memo_prompt_contract import (
    memo_block_template,
    memo_output_protocol,
    memo_reminder,
)
from app.agents.memo_validator import MemoContext, MemoIssue, MemoValidationFailure, validate_memo
from app.agents.prompt_builder import _OUTPUT_PROTOCOL_COURT, _TAIL_REMINDER_COURT
from app.domain.court import MINISTER_SEATS, CourtSeat


_EXPECTED_COMPOSITE_LINES = {
    CourtSeat.WAR_MINISTER: (
        "PARAMETERS_1: commitment=<数值或 NONE>",
        "BUDGET_REQUEST: gold=<数值> | manpower=AUTO",
    ),
    CourtSeat.FINANCE_MINISTER: (
        "BUDGET_CEILING: gold=<数值> | manpower=<数值> | food=<数值>",
        "DEFICIT_FORECAST: turns=<整数或 NONE> | verdict=<SOLVENT 或 STRAINED 或 CRISIS>",
        "CUT_RECOMMENDATION: seat=<席位名或 NONE> | gold=<数值> | reason=<≤40 字>",
    ),
    CourtSeat.FOREIGN_MINISTER: (
        "THREAT_RANKING: <国家 ID>><国家 ID>><国家 ID>",
        "PROPOSED_DIPLOMATIC_1: <动作名> | <对象国家 ID 或 NONE> | <内容或条款>",
        "BUDGET_REQUEST: gold=<数值>",
    ),
    CourtSeat.INTERIOR_MINISTER: (
        "MOBILIZATION_LIMIT: manpower=<数值> | stability_cost=<两位小数>",
        "STABILITY_FORECAST: turns=<整数或 NONE> | verdict=<STABLE 或 STRAINED 或 CRISIS>",
        "FACTION_MOOD: <派系名>=<态度> | <派系名>=<态度> | <派系名>=<态度>",
    ),
}


def test_each_template_uses_fixed_seat_and_parser_field_order() -> None:
    for seat in MINISTER_SEATS:
        template = memo_block_template(seat)
        assert f"SEAT: {seat.value}" in template
        assert "SEAT: <" not in template
        body = template.removeprefix("<MEMO>\n").removesuffix("\n</MEMO>")
        field_order = tuple(line.partition(":")[0] for line in body.splitlines())
        assert field_order == MEMO_FIELDS_BY_SEAT[seat]


def test_composite_field_shapes_match_appendices_exactly() -> None:
    for seat, required_lines in _EXPECTED_COMPOSITE_LINES.items():
        protocol = memo_output_protocol(seat)
        for line in required_lines:
            assert line in protocol
        assert f"SEAT 写 {seat.value}" in memo_reminder(seat)


def test_protocols_do_not_contain_run_20260808_wrong_dialects() -> None:
    blob = "\n".join(memo_output_protocol(seat) for seat in MINISTER_SEATS)
    forbidden = (
        "BUDGET_REQUEST 写「金 <数字> 兵 <数字>」",
        "BUDGET_CEILING 写「金 <数字> 兵 <数字> 粮 <数字>」",
        "THREAT_RANKING 按威胁从大到小排国家 ID，用顿号分隔",
        "每条外交动作写成「<动作> <目标国 ID> <内容>」",
        "MOBILIZATION_LIMIT 写「可征 <数字> 民心损耗 <小数>」",
        "DEFICIT_FORECAST 写「<数字> 回合后见底」",
        "STABILITY_FORECAST 写「<数字> 回合后失控」",
        "ASSESSMENT 不超过 80 字",
        "RISK_IF_IGNORED 不超过 60 字",
        "TO_MONARCH 不超过 60 字",
    )
    for phrase in forbidden:
        assert phrase not in blob


def test_parallel_budget_contract_is_explicit_for_finance_and_interior() -> None:
    finance = memo_output_protocol(CourtSeat.FINANCE_MINISTER)
    interior = memo_output_protocol(CourtSeat.INTERIOR_MINISTER, civ_enabled=True)
    assert "财政与内政同属第一波并行上奏" in finance
    assert "不是已经拨付给内政的预算" in finance
    assert "看不到内政本回合的营造与学政请款" in finance
    assert "预先给君主的削减优先级" in finance
    assert "不得假定已经看到任何一席本回合的实际请款" in finance
    assert "你与财政大臣同属第一波并行上奏" in interior
    assert "看不到本回合 BUDGET_CEILING" in interior
    assert "BUDGET_REQUEST 是交由君主裁断的需求申请" in interior
    assert "不得假定全额到账" in interior


def test_finance_deficit_contract_uses_settled_static_cashflow_only() -> None:
    finance = memo_output_protocol(CourtSeat.FINANCE_MINISTER)
    assert "【收支基线】静态续航" in finance
    assert "只重复已结算净收支" in finance
    assert "并行请款、后续行动、驻军或收入变动" in finance
    assert "当既成支出" in finance


def test_monarch_ruling_contract_requires_one_status_per_seat() -> None:
    for seat in MINISTER_SEATS:
        assert f"{seat.value}: <ADOPTED、PARTIAL 或 REJECTED>" in _OUTPUT_PROTOCOL_COURT
    assert "ADOPTED_FROM:" not in _OUTPUT_PROTOCOL_COURT
    assert "PARTIAL（只采纳一部分" in _OUTPUT_PROTOCOL_COURT
    assert "四行必须全部填写" in _OUTPUT_PROTOCOL_COURT
    assert "RULING_REASON" in _TAIL_REMINDER_COURT


def test_non_aggression_duration_is_explicit_in_both_decision_prompts() -> None:
    rule = "一经对方接受，固定持续 10 回合"
    assert rule in memo_output_protocol(CourtSeat.FOREIGN_MINISTER)
    assert rule in _OUTPUT_PROTOCOL_COURT
    assert "期限文字都不生效" in memo_output_protocol(CourtSeat.FOREIGN_MINISTER)


_VALID_MEMOS = {
    CourtSeat.WAR_MINISTER: """<MEMO>
SEAT: WAR_MINISTER
STANCE: 守住北线
ASSESSMENT: 当前宜侦察固防。
PROPOSED_ACTION_1: HOLD
TARGET_1: NONE
PARAMETERS_1: commitment=NONE
PROPOSED_ACTION_2: NONE
TARGET_2: NONE
PARAMETERS_2: NONE
PROPOSED_ACTION_3: NONE
TARGET_3: NONE
PARAMETERS_3: NONE
BUDGET_REQUEST: gold=0 | manpower=AUTO
URGENCY: 2
RISK_IF_IGNORED: 防线可能失察。
TO_MONARCH: 请准固守。
</MEMO>""",
    CourtSeat.FINANCE_MINISTER: """<MEMO>
SEAT: FINANCE_MINISTER
STANCE: 量入为出
ASSESSMENT: 国库尚可但不宜透支。
BUDGET_CEILING: gold=900 | manpower=600 | food=180
DEFICIT_FORECAST: turns=NONE | verdict=SOLVENT
CUT_RECOMMENDATION: seat=NONE | gold=0 | reason=NONE
REVENUE_NOTE: 现有收入尚稳。
URGENCY: 2
RISK_IF_IGNORED: 破限将使国库承压。
TO_MONARCH: 请守今日上限。
</MEMO>""",
    CourtSeat.FOREIGN_MINISTER: """<MEMO>
SEAT: FOREIGN_MINISTER
STANCE: 先稳邻邦
ASSESSMENT: 应先维持现有关系。
THREAT_RANKING: draken>elyria>borealis
PROPOSED_DIPLOMATIC_1: SEND_SECRET_MESSAGE | draken | 愿交换边境消息。
PROPOSED_DIPLOMATIC_2: NONE
REPUTATION_COST: 暂无明显代价。
BUDGET_REQUEST: gold=50
URGENCY: 3
RISK_IF_IGNORED: 或失去沟通窗口。
TO_MONARCH: 请准遣使。
</MEMO>""",
    CourtSeat.INTERIOR_MINISTER: """<MEMO>
SEAT: INTERIOR_MINISTER
STANCE: 惜用民力
ASSESSMENT: 民心尚稳但不宜重征。
MOBILIZATION_LIMIT: manpower=600 | stability_cost=0.05
STABILITY_FORECAST: turns=NONE | verdict=STABLE
FACTION_MOOD: 商人=SUPPORT | 农人=UNEASY | 军户=SUPPORT
LONG_TERM_NOTE: 十回合后人口恢复才会显效。
URGENCY: 2
RISK_IF_IGNORED: 重征会积累不满。
TO_MONARCH: 请守征发红线。
</MEMO>""",
}


def _context(seat: CourtSeat) -> MemoContext:
    return MemoContext(
        seat=seat,
        legal_military_actions={"HOLD": ()},
        legal_diplomatic_actions={"SEND_SECRET_MESSAGE": ("draken",)},
        known_country_ids=frozenset({"draken", "elyria", "borealis"}),
        known_faction_names=frozenset({"商人", "农人", "军户"}),
        faction_mood_facts_available=True,
        stock_gold=3000,
        stock_manpower=3000,
        stock_food=900,
    )


def test_appendix_compliant_memos_validate_without_repair() -> None:
    for seat, text in _VALID_MEMOS.items():
        memo = validate_memo(parse(text), context=_context(seat))
        assert memo.seat is seat


def test_war_manpower_and_mobilization_costs_are_system_derived() -> None:
    text = (
        _VALID_MEMOS[CourtSeat.WAR_MINISTER]
        .replace("PROPOSED_ACTION_1: HOLD", "PROPOSED_ACTION_1: MOBILIZE")
        .replace("PARAMETERS_1: commitment=NONE", "PARAMETERS_1: commitment=0.18")
        # 兼容旧模型的数值输入，但系统核算必须覆盖不一致的人力值。
        .replace("gold=0 | manpower=AUTO", "gold=260 | manpower=300")
    )
    context = replace(
        _context(CourtSeat.WAR_MINISTER),
        legal_military_actions={"MOBILIZE": ()},
        commitment_ranges={"MOBILIZE": (0.05, 0.40)},
        stock_manpower=2655,
        mobilize_ratio_default=0.10,
        mobilize_cost_per_troop=0.05,
        mobilize_stability_cost=0.03,
    )
    memo = validate_memo(parse(text), context=context)
    assert memo.budget_request_manpower == 478
    assert memo.estimated_mobilization_gold == 24
    assert memo.estimated_mobilization_stability_cost == 0.03
    assert "SYSTEM_DERIVED:BUDGET_REQUEST.manpower:300->478" in memo.normalization_warnings


def test_repeated_mobilize_uses_remaining_manpower_per_engine_slot() -> None:
    text = (
        _VALID_MEMOS[CourtSeat.WAR_MINISTER]
        .replace("PROPOSED_ACTION_1: HOLD", "PROPOSED_ACTION_1: MOBILIZE")
        .replace("PARAMETERS_1: commitment=NONE", "PARAMETERS_1: commitment=0.20")
        .replace("PROPOSED_ACTION_2: NONE", "PROPOSED_ACTION_2: MOBILIZE")
        .replace("PARAMETERS_2: NONE", "PARAMETERS_2: commitment=0.20")
    )
    context = replace(
        _context(CourtSeat.WAR_MINISTER),
        legal_military_actions={"MOBILIZE": ()},
        commitment_ranges={"MOBILIZE": (0.05, 0.40)},
        stock_manpower=1000,
        mobilize_ratio_default=0.10,
        mobilize_cost_per_troop=0.05,
        mobilize_stability_cost=0.03,
    )
    memo = validate_memo(parse(text), context=context)
    assert memo.budget_request_manpower == 360  # 200 + ceil(800 * 0.20)
    assert memo.estimated_mobilization_gold == 18
    assert memo.estimated_mobilization_stability_cost == 0.06


def test_run_20260808_chinese_composite_keys_fail_for_documented_reason() -> None:
    broken = {
        CourtSeat.WAR_MINISTER: _VALID_MEMOS[CourtSeat.WAR_MINISTER].replace(
            "BUDGET_REQUEST: gold=0 | manpower=AUTO", "BUDGET_REQUEST: 金=2200 | 兵=900"
        ),
        CourtSeat.FINANCE_MINISTER: _VALID_MEMOS[CourtSeat.FINANCE_MINISTER].replace(
            "BUDGET_CEILING: gold=900 | manpower=600 | food=180",
            "BUDGET_CEILING: 金=900 | 兵=600 | 粮=180",
        ),
        CourtSeat.INTERIOR_MINISTER: _VALID_MEMOS[CourtSeat.INTERIOR_MINISTER].replace(
            "MOBILIZATION_LIMIT: manpower=600 | stability_cost=0.05",
            "MOBILIZATION_LIMIT: 可征=800 | 民心损耗=0.05",
        ),
    }
    for seat, text in broken.items():
        try:
            validate_memo(parse(text), context=_context(seat))
        except MemoValidationFailure as failure:
            assert failure.issue is MemoIssue.MALFORMED_FIELD
        else:
            raise AssertionError(f"{seat.value} 的旧中文复合键不应被严格契约接受")


def test_unavailable_faction_moods_are_dropped_without_sicking_the_memo() -> None:
    """名字是协议词表，不是机制 16 的态度事实。"""
    context = replace(
        _context(CourtSeat.INTERIOR_MINISTER),
        faction_mood_facts_available=False,
    )
    memo = validate_memo(
        parse(_VALID_MEMOS[CourtSeat.INTERIOR_MINISTER]), context=context
    )

    assert memo.faction_mood == []
    assert "UNAVAILABLE_FACT:FACTION_MOOD" in memo.normalization_warnings


def test_forecasts_outside_the_observation_window_are_dropped_not_retimed() -> None:
    """局外期限无法进入信任回读，更不能被篡改成局内的另一条预测。"""
    finance = validate_memo(
        parse(
            _VALID_MEMOS[CourtSeat.FINANCE_MINISTER].replace(
                "turns=NONE", "turns=44"
            )
        ),
        context=replace(
            _context(CourtSeat.FINANCE_MINISTER), prediction_horizon_turns=3
        ),
    )
    interior = validate_memo(
        parse(
            _VALID_MEMOS[CourtSeat.INTERIOR_MINISTER].replace(
                "turns=NONE", "turns=44"
            )
        ),
        context=replace(
            _context(CourtSeat.INTERIOR_MINISTER), prediction_horizon_turns=3
        ),
    )

    assert finance.deficit_forecast_turns is None
    assert interior.stability_forecast_turns is None
    assert any(
        warning.startswith("DROPPED_OUTSIDE_OBSERVATION_WINDOW:DEFICIT_FORECAST.turns")
        for warning in finance.normalization_warnings
    )
    assert any(
        warning.startswith("DROPPED_OUTSIDE_OBSERVATION_WINDOW:STABILITY_FORECAST.turns")
        for warning in interior.normalization_warnings
    )


def test_court_memo_forecasts_do_not_render_unknown_as_a_future_disaster() -> None:
    """NONE 是未预测到，不是「未知回合后见底/失控」。"""
    from app.agents.seat_prompt_renderer import (
        _finance_request_lines,
        _interior_request_lines,
    )

    finance = validate_memo(
        parse(_VALID_MEMOS[CourtSeat.FINANCE_MINISTER]),
        context=_context(CourtSeat.FINANCE_MINISTER),
    )
    interior = validate_memo(
        parse(_VALID_MEMOS[CourtSeat.INTERIOR_MINISTER]),
        context=_context(CourtSeat.INTERIOR_MINISTER),
    )

    finance_lines = _finance_request_lines(finance)
    interior_lines = _interior_request_lines(interior)
    assert any("赤字：本局观察期内未预测见底" in line for line in finance_lines)
    assert any("民情预测：本局观察期内未预测跌档" in line for line in interior_lines)
    assert all("未知 回合后" not in line for line in finance_lines + interior_lines)
