"""席位提示词渲染器 & 人格文案单测（施工文档 §0.4 / §5.4 / 附录 E）。

新增文件。沙盒无网，只测纯 Python，不导入 fastapi 或任何路由模块。
断言尽量以被测模块自身导出的常量为基准，避免把中文字面量写死在测试里。
"""
from __future__ import annotations

from app.agents.memo_parser import MEMO_FIELDS_BY_SEAT
from app.agents.seat_persona_text import (
    BELIEF_TEXT,
    BELIEF_TIER_HIGH,
    BELIEF_TIER_LOW,
    TEMPERAMENT_TEXT,
    belief_label,
    belief_text,
    belief_tier,
    temperament_text,
)
from app.agents.seat_prompt_renderer import (
    ABSENT_LINE,
    MEMO_LINE_LABELS,
    SEAT_DUTY,
    SEAT_SECTION_ORDER,
    SEAT_TITLE,
    render_court_memos_block,
    render_seat_prompt,
    _persona_lines,
)
from app.domain.court import CourtBelief, CourtSeat, SeatOutcome, SeatPersona
from app.domain.court_memos import AdvisoryLimits, LimitSource, WarMemo, WarMemoProposal


class _Result:
    """鸭子类型的席位结果：渲染器只读 seat/memo/outcome/reason 四属性。"""

    def __init__(self, seat, memo=None, outcome=SeatOutcome.SICK, reason="timeout"):
        self.seat = seat
        self.memo = memo
        self.outcome = outcome
        self.reason = reason


def _war_memo() -> WarMemo:
    """与 test_court_api 一致的最小 WarMemo，已知能过 pydantic 校验。"""
    return WarMemo(
        seat=CourtSeat.WAR_MINISTER,
        urgency=4,
        proposals=[WarMemoProposal(action="ASSAULT", target="borealis", commitment=0.4)],
        budget_request_gold=0,
        budget_request_manpower=0,
    )


_MINISTERS = (
    CourtSeat.WAR_MINISTER,
    CourtSeat.FINANCE_MINISTER,
    CourtSeat.FOREIGN_MINISTER,
    CourtSeat.INTERIOR_MINISTER,
)


# ------------------------------------------------------------ 常量结构（§0.4）
def test_seat_section_order_is_seven_parts() -> None:
    assert SEAT_SECTION_ORDER == (
        "ROLE",
        "OUTPUT_PROTOCOL",
        "MEMORY",
        "DASHBOARD",
        "CONSTRAINTS",
        "QUESTION",
        "REMINDER",
    )


def test_memo_fields_by_seat_counts_match_spec() -> None:
    assert CourtSeat.MONARCH not in MEMO_FIELDS_BY_SEAT
    assert len(MEMO_FIELDS_BY_SEAT) == 4
    assert len(MEMO_FIELDS_BY_SEAT[CourtSeat.WAR_MINISTER]) == 16
    assert len(MEMO_FIELDS_BY_SEAT[CourtSeat.FINANCE_MINISTER]) == 10
    assert len(MEMO_FIELDS_BY_SEAT[CourtSeat.FOREIGN_MINISTER]) == 11
    assert len(MEMO_FIELDS_BY_SEAT[CourtSeat.INTERIOR_MINISTER]) == 10


def test_seat_title_and_duty_membership() -> None:
    assert set(SEAT_TITLE) == set(_MINISTERS) | {CourtSeat.MONARCH}
    assert len(SEAT_TITLE) == 5
    # 君主有称谓但无「职责」条目（君主不写大臣式 duty）。
    assert CourtSeat.MONARCH not in SEAT_DUTY
    assert set(SEAT_DUTY) == set(_MINISTERS)


# ------------------------------------------------------------ 人格文案（§5.4）
def test_belief_tier_thresholds_and_clamping() -> None:
    assert belief_tier(0.0) == 0
    assert belief_tier(BELIEF_TIER_LOW - 0.01) == 0
    assert belief_tier(BELIEF_TIER_LOW) == 1
    assert belief_tier(BELIEF_TIER_HIGH - 0.01) == 1
    assert belief_tier(BELIEF_TIER_HIGH) == 2
    # 越界入参夹紧而非报错。
    assert belief_tier(-5.0) == 0
    assert belief_tier(9.0) == 2


def test_belief_text_known_and_unknown_key() -> None:
    key = next(iter(BELIEF_TEXT))
    name, _low, _mid, high = BELIEF_TEXT[key]
    rendered = belief_text(key, 0.95)  # 高档
    assert name in rendered and high in rendered
    # 未登记键退回中性描述，且保留原键名、不伪造主张。
    fallback = belief_text("__nope__", 0.5)
    assert "__nope__" in fallback
    assert name not in fallback


def test_belief_label_known_and_unknown_key() -> None:
    assert belief_label("stability_priority") == "民心为重"
    # 未登记键保留原值，避免擅自给新机制键编中文含义。
    assert belief_label("__nope__") == "__nope__"


def test_persona_obsession_uses_chinese_belief_label() -> None:
    persona = SeatPersona(
        persona_id="p-stability",
        beliefs=(
            CourtBelief(key="stability_priority", value=0.8),
            CourtBelief(key="welfare_focus", value=0.7),
        ),
        temperament_tags=("stern", "bold"),
        obsession_belief_key="stability_priority",
        obsession_strength=0.8,
    )
    rendered = "\n".join(_persona_lines(persona))
    assert "【你的执念】你在「民心为重」" in rendered
    assert "stability_priority" not in rendered


def test_all_known_persona_obsessions_render_chinese_labels() -> None:
    """发布前防线：任何已登记信念键都不得回流到中文提示词里。"""
    for key in BELIEF_TEXT:
        other_key = next(candidate for candidate in BELIEF_TEXT if candidate != key)
        persona = SeatPersona(
            persona_id=f"p-{key}",
            beliefs=(
                CourtBelief(key=key, value=0.8),
                CourtBelief(key=other_key, value=0.7),
            ),
            temperament_tags=("stern", "bold"),
            obsession_belief_key=key,
            obsession_strength=0.8,
        )
        rendered = "\n".join(_persona_lines(persona))
        assert f"「{belief_label(key)}」" in rendered
        assert f"「{key}」" not in rendered


def test_temperament_text_known_and_unknown_tag() -> None:
    tag = next(iter(TEMPERAMENT_TEXT))
    word, desc = TEMPERAMENT_TEXT[tag]
    rendered = temperament_text(tag)
    assert word in rendered and desc in rendered
    assert "__nah__" in temperament_text("__nah__")


# ------------------------------------------------------------ 渲染函数
def test_render_seat_prompt_rejects_monarch() -> None:
    """君主不走大臣渲染路径，应抛 ValueError。"""
    raised = False
    try:
        render_seat_prompt(_Result(CourtSeat.MONARCH))
    except ValueError:
        raised = True
    assert raised


def test_court_memos_block_lists_all_four_sick_seats_once() -> None:
    block = render_court_memos_block([_Result(s) for s in _MINISTERS])
    assert block.startswith("[COURT_MEMOS]")
    for seat in _MINISTERS:
        assert block.count(SEAT_TITLE[seat]) == 1
    # 称病席位堆在末尾而非跳过：四席各有一条缺席提示。
    assert block.count(ABSENT_LINE) == 4


def test_court_memos_block_orders_speaking_seat_before_sick() -> None:
    war = _Result(
        CourtSeat.WAR_MINISTER, memo=_war_memo(), outcome=SeatOutcome.COMPLETED, reason=""
    )
    results = [
        _Result(CourtSeat.FINANCE_MINISTER),
        war,
        _Result(CourtSeat.FOREIGN_MINISTER),
        _Result(CourtSeat.INTERIOR_MINISTER),
    ]
    block = render_court_memos_block(results)
    war_pos = block.index(SEAT_TITLE[CourtSeat.WAR_MINISTER])
    for sick in (
        CourtSeat.FINANCE_MINISTER,
        CourtSeat.FOREIGN_MINISTER,
        CourtSeat.INTERIOR_MINISTER,
    ):
        assert war_pos < block.index(SEAT_TITLE[sick])
    # 走了 memo 渲染路径：出现「主张」「呈君之言」标签。
    assert MEMO_LINE_LABELS[0] in block
    assert MEMO_LINE_LABELS[4] in block
    # 其余三席仍以缺席提示列出。
    assert block.count(ABSENT_LINE) == 3


def test_war_request_shows_system_derived_mobilization_estimate() -> None:
    memo = _war_memo().model_copy(
        update={
            "budget_request_gold": 260,
            "budget_request_manpower": 478,
            "estimated_mobilization_gold": 24,
            "estimated_mobilization_stability_cost": 0.03,
        }
    )
    block = render_court_memos_block(
        [_Result(CourtSeat.WAR_MINISTER, memo=memo, outcome=SeatOutcome.COMPLETED)]
    )
    assert "所请：金 260" in block
    assert "系统核算动员：新增征召 478，金 24，稳定损失 0.03" in block
    assert "所请：金 260，兵" not in block


def test_court_memos_block_appends_advisory_when_limits_given() -> None:
    speaking = [
        _Result(
            CourtSeat.WAR_MINISTER, memo=_war_memo(), outcome=SeatOutcome.COMPLETED, reason=""
        )
    ]
    limits = AdvisoryLimits(
        finance_gold=1000,
        finance_manpower=500,
        finance_food=200,
        finance_source=LimitSource.MEMO,
        interior_manpower=400,
        interior_source=LimitSource.MEMO,
        stability_cost=0.05,
        stability_cost_source=LimitSource.MEMO,
    )
    assert len(render_court_memos_block(speaking, limits=limits)) > len(
        render_court_memos_block(speaking)
    )


def test_degraded_stock_advisory_uses_current_turn_post_upkeep_wording() -> None:
    """称病回退是本回合事实，不能被渲染成上一回合的不可靠估算。"""
    limits = AdvisoryLimits(
        finance_gold=1000,
        finance_manpower=500,
        finance_food=200,
        finance_source=LimitSource.DEGRADED_STOCK,
        interior_manpower=400,
        interior_source=LimitSource.DEGRADED_STOCK,
        stability_cost=None,
        stability_cost_source=LimitSource.UNKNOWN,
    )
    rendered = render_court_memos_block([], limits=limits)
    assert rendered.count("本回合 UPKEEP 结算后真实存量回退") == 4
    assert "据上回合存量推算" not in rendered
    assert "可能不准" not in rendered
