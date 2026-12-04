"""内政席文明层的仪表盘、职分红线与君主朝议段（机制 11 / 14）。

两条主线：

1. **兼容门**：``ruleset_id`` 为空时，内政提示词里不得出现任何文明层字样；
   君主朝议段也不得多出三行。这是 B0 体量基线（内政 4365 字 / 2404 token）
   仍然成立的前提。
2. **文明局**：仪表盘要把可营造格键、本回合上限、可研清单与一回合时滞四件事列清，
   并且列出的格键必须与校验器收到的白名单**同一份**——否则会出现「仪表盘没列
   却被判合法」或反之的错位。

为何不把文明局的 token 数钉成断言：可营造格键行的长度随国土变，钉死它等于把情境
数据钉死。这里只看硬墙 ``TOTAL_BUDGET``；实测体量已登 ``docs/BALANCE_LEDGER.md``。
"""
from app.agents.court_state_compiler import CivGrantRuleFact, memo_context_for
from app.agents.prompt_builder import TOTAL_BUDGET
from app.agents.seat_prompt_renderer import (
    _SCOPE_RULES,
    INTERIOR_BUILDABLE_CELLS_LISTED_MAX,
    render_court_memos_block,
    render_seat_prompt,
)
from app.agents.tokens import estimate_tokens
from app.domain.civ import CellState, WorksOrder, WorksRequest
from app.domain.court import CourtSeat
from app.domain.court_memos import InteriorMemo
from app.domain.enums import FacilityKind, WorksStatus
from app.domain.modifiers import reset_registries, turn_modifiers
from app.engine.civ_court_hooks import initialize_court_civ_state, preview_court_upkeep_hook
from app.engine.registry_bootstrap import bootstrap_registries
from tests._court_baseline_fixture import (
    SeatResult,
    advisory_limits,
    baseline_country_id,
    build_world,
    full_minister_memos,
    seat_view,
)

SEAT = CourtSeat.INTERIOR_MINISTER
CIV_HEADING = "【营造与学政】"


def _civ_world(*, stride: int = 2, slots: int = 2):
    """开了文明层的世界：``stride`` 控制多少格有空营造位。

    ``cell_state`` 是 A 侧容器，本测试只往里摆事实、不调 A 的任何写入路径；
    营造位为 0 的格必须不出现在仪表盘上，这一点正是下面那条断言要看的。
    """
    world = build_world("sim-b1-civ-prompt")
    world.ruleset_id = "classical"
    country_id = baseline_country_id(world)
    for i, cell in enumerate(world.controlled_hexes(country_id)):
        world.cell_state[cell.key] = CellState(
            cell_key=cell.key,
            facility_slots=slots if i % stride == 0 else 0,
        )
    return world, country_id


def _interior_prompt(world, country_id: str) -> str:
    return render_seat_prompt(seat_view(world, SEAT, country_id))[1]


def _interior_memo() -> InteriorMemo:
    memos = full_minister_memos("beteria")
    return next(r.memo for r in memos if isinstance(r.memo, InteriorMemo))


# ------------------------------------------------------------------- 兼容门
def test_compat_interior_prompt_has_no_civ_lines():
    world = build_world("sim-b1-compat-prompt")
    prompt = _interior_prompt(world, baseline_country_id(world))
    assert CIV_HEADING not in prompt
    for token in ("PROPOSED_WORKS", "RESEARCH_FOCUS", "BUDGET_REQUEST"):
        assert token not in prompt
    # 职分红线的第一条仍是 B0 的原文（「本朝目前没有可供你调度的……」）。
    assert _SCOPE_RULES[SEAT][0] in prompt


def test_compat_court_memos_block_has_no_civ_lines():
    block = render_court_memos_block(
        [SeatResult(SEAT, _interior_memo())], limits=advisory_limits()
    )
    assert "所请钱粮" not in block
    assert "拟营造" not in block
    assert "【文明层裁断结算】" not in block


# ------------------------------------------------------------------- 文明局
def test_civ_interior_dashboard_lists_buildable_cells_and_limit():
    world, country_id = _civ_world()
    view = seat_view(world, SEAT, country_id)
    prompt = render_seat_prompt(view)[1]
    assert CIV_HEADING in prompt
    assert "PROPOSED_WORKS" in prompt
    keys = view.visible_facts.buildable_cell_keys
    assert keys, "夹具应至少给出一个有空营造位的格"
    for key in keys[:INTERIOR_BUILDABLE_CELLS_LISTED_MAX]:
        assert key in prompt
    assert f"本回合最多提请 {view.visible_facts.max_proposed_works_per_turn} 项营造" in prompt


def test_first_wave_parallel_budget_context_is_explicit():
    world, country_id = _civ_world()
    interior_prompt = _interior_prompt(world, country_id)
    finance_prompt = render_seat_prompt(
        seat_view(world, CourtSeat.FINANCE_MINISTER, country_id)
    )[1]
    assert "你与财政大臣同属第一波并行上奏" in interior_prompt
    assert "看不到本回合 BUDGET_CEILING" in interior_prompt
    assert "所请钱粮须待君主裁断，并非已获拨款" in interior_prompt
    assert "你与内政大臣同属今日第一波、同时上奏" in finance_prompt
    assert "你看不到其本回合的营造与学政请款" in finance_prompt
    assert "内政与你并行上奏，不会看到本回合的上限" in finance_prompt


def test_finance_prompt_exposes_auditable_static_cashflow_runway():
    world, country_id = _civ_world()
    country = world.countries[country_id]
    country.treasury = 101
    country.income_per_turn = -25
    prompt = render_seat_prompt(
        seat_view(world, CourtSeat.FINANCE_MINISTER, country_id)
    )[1]
    assert "【收支基线】" in prompt
    assert "税收+贸易−军费−前线补给；净 -25 金/回合" in prompt
    assert "静态续航 5 回合；DEFICIT_FORECAST.turns=5" in prompt
    assert "未计并行请款、后续行动、占领驻军或收入波动" in prompt

    country.treasury = 250
    country.income_per_turn = 10
    solvent_prompt = render_seat_prompt(
        seat_view(world, CourtSeat.FINANCE_MINISTER, country_id)
    )[1]
    assert "税收+贸易−军费−前线补给；净 +10 金/回合" in solvent_prompt
    assert "净收支非负；DEFICIT_FORECAST.turns=NONE" in solvent_prompt


def test_civ_interior_scope_rule_replaces_the_no_works_line():
    world, country_id = _civ_world()
    prompt = _interior_prompt(world, country_id)
    # 第一条原文说「没有可供你调度的营造」，机制 11 上线后它就是假话。
    assert _SCOPE_RULES[SEAT][0] not in prompt
    assert "本朝已有营造与学政可供你调度" in prompt
    # 其余各条一字不改（按下标替换，不重抄）。
    for rule in _SCOPE_RULES[SEAT][1:]:
        assert rule in prompt


def test_civ_dashboard_truncates_cell_list_but_states_the_total():
    world, country_id = _civ_world(stride=1)
    view = seat_view(world, SEAT, country_id)
    total = len(view.visible_facts.buildable_cell_keys)
    assert total > INTERIOR_BUILDABLE_CELLS_LISTED_MAX, "本用例需要一个会被截断的国土"
    prompt = render_seat_prompt(view)[1]
    # 截断本身必须让模型看见，否则就是「只有这 12 格可建」的假事实（D-167）。
    assert f"共 {total} 格" in prompt
    assert f"只列前 {INTERIOR_BUILDABLE_CELLS_LISTED_MAX} 格" in prompt


def test_civ_dashboard_says_none_when_no_slot_is_free():
    world, country_id = _civ_world(slots=0)
    view = seat_view(world, SEAT, country_id)
    assert view.visible_facts.buildable_cell_keys == ()
    prompt = render_seat_prompt(view)[1]
    assert "可营造格键：NONE" in prompt


def test_civ_dashboard_lists_facility_cards_with_real_costs_and_effects():
    world, country_id = _civ_world()
    prompt = _interior_prompt(world, country_id)
    assert "【可营造设施卡】（PROPOSED_WORKS 照抄设施 ID）" in prompt
    assert (
        "· GRANARY｜粮仓｜金 160｜产能 60｜工期 5.00 年"
        "｜用途 储粮备荒并扩充人口承载"
        "｜数值 粮食产出 倍率 ×1.20；人口上限 倍率 ×1.15"
    ) in prompt
    assert (
        "· ROAD｜驿道｜金 120｜产能 40｜工期 4.00 年"
        "｜用途 连通军需与地方交通｜数值 补给范围 倍率 ×1.15"
    ) in prompt
    assert "【在建工程】NONE" in prompt


def test_first_turn_upkeep_exposes_all_civ_facts():
    reset_registries()
    try:
        bootstrap_registries()
        world, country_id = _civ_world()
        initialize_court_civ_state(world, 1)
        turn_modifiers(world, 1)
        preview_court_upkeep_hook(world, 1)
        view = seat_view(world, SEAT, country_id)
        prompt = render_seat_prompt(view)[1]
        assert "【时代】邦国初兴" in prompt
        assert "【本朝之志】整饬国计、充盈府库" in prompt
        assert "【当前国策】内政重心：兴土木" in prompt
        assert "【可研科技卡】（RESEARCH_FOCUS 的 tech 照抄科技 ID）" in prompt
        assert "科研配款：每新增 1 研究点需配 10.00 金" in prompt
        assert (
            "· era_1_tech_a｜轮作农法｜成本 8.00 研究点"
            "｜效果 粮食产出 倍率 ×1.05｜前置 NONE｜解锁 NONE"
        ) in prompt
        assert (
            "· era_1_tech_b｜青铜冶铸｜成本 9.00 研究点"
            "｜效果 工业产出 倍率 ×1.05｜前置 NONE｜解锁 作坊（WORKSHOP）"
        ) in prompt
        facts = view.visible_facts
        assert tuple(item.tech_id for item in facts.researchable_techs) == (
            "era_1_tech_a", "era_1_tech_b"
        )
        assert facts.researchable_tech_ids == ("era_1_tech_a", "era_1_tech_b")
        assert facts.research_gold_per_point == 10.0
        assert all(
            item.facility_id != "WORKSHOP" for item in facts.buildable_facilities
        ), "未解锁工坊不得混入可营造设施卡"
    finally:
        reset_registries()


def test_research_card_resolves_prerequisite_name():
    reset_registries()
    try:
        bootstrap_registries()
        world, country_id = _civ_world()
        initialize_court_civ_state(world, 1)
        world.country_tech[country_id].unlocked = ["era_1_tech_a"]
        world.country_tech[country_id].current_focus = ""
        prompt = _interior_prompt(world, country_id)
        assert (
            "· era_1_tech_c｜筑城术｜成本 7.00 研究点"
            "｜效果 防御工事 倍率 ×1.08"
            "｜前置 轮作农法（era_1_tech_a）｜解锁 NONE"
        ) in prompt
    finally:
        reset_registries()


def test_pending_work_occupies_slot_and_is_rendered():
    world, country_id = _civ_world(slots=1)
    before = seat_view(world, SEAT, country_id).visible_facts.buildable_cell_keys
    assert before
    cell_key = before[0]
    world.works_queue[country_id] = [WorksOrder(
        order_id="order-d220", country_id=country_id,
        facility=FacilityKind.GRANARY, cell_key=cell_key, priority=1,
        status=WorksStatus.IN_PROGRESS, industry_required=60.0,
        industry_invested=18.0, started_turn=2,
    )]
    view = seat_view(world, SEAT, country_id)
    assert cell_key not in view.visible_facts.buildable_cell_keys
    prompt = render_seat_prompt(view)[1]
    assert f"粮仓（GRANARY）@{cell_key}｜IN_PROGRESS" in prompt
    assert "产能 18.00 / 60.00｜始于第 2 回合" in prompt


def test_civ_interior_prompt_stays_within_total_budget():
    world, country_id = _civ_world(stride=1)
    prompt = _interior_prompt(world, country_id)
    assert estimate_tokens(prompt) < TOTAL_BUDGET


def test_memo_context_carries_the_same_cell_whitelist_as_the_dashboard():
    world, country_id = _civ_world()
    view = seat_view(world, SEAT, country_id)
    context = memo_context_for(view, world=world)
    assert context.civ_enabled is True
    assert context.max_proposed_works_per_turn == view.visible_facts.max_proposed_works_per_turn
    assert context.known_cell_keys == frozenset(view.visible_facts.buildable_cell_keys)
    # 可研清单要等 B2 的 tech.yaml；在那之前它必须是空集（D-165）。
    assert context.researchable_tech_ids == frozenset()


def test_compat_memo_context_leaves_civ_facts_off():
    world = build_world("sim-b1-compat-ctx")
    context = memo_context_for(seat_view(world, SEAT, baseline_country_id(world)))
    assert context.civ_enabled is False
    assert context.max_proposed_works_per_turn == 0
    assert context.known_cell_keys == frozenset()


def test_monarch_view_exposes_current_civ_grant_rules():
    world, country_id = _civ_world()
    view = seat_view(world, CourtSeat.MONARCH, country_id)
    fact = view.visible_facts.civ_grant_rules
    assert fact is not None
    assert fact.treasury_gold == float(world.countries[country_id].treasury)
    assert fact.adopted_factor == 1.0
    assert fact.partial_factor == 0.5


def test_court_memos_block_explains_civ_grant_settlement():
    block = render_court_memos_block(
        [],
        civ_grant_rules=CivGrantRuleFact(
            treasury_gold=725.0,
            adopted_factor=1.0,
            partial_factor=0.5,
        ),
    )
    assert "【文明层裁断结算】" in block
    assert "当前国库快照：金 725.00" in block
    assert "ADOPTED ×1.00；PARTIAL ×0.50；REJECTED ×0.00" in block
    assert "先为军务、外务按各自裁断留款，再拨内政" in block
    assert "内政先拨营造，再以余款拨学政" in block
    assert "RESEARCH_FOCUS 的 share 不随 PARTIAL 折半" in block
    assert "本回合裁定，下回合消费" in block
    assert "财政大臣的裁断只评价预算建议，不直接产生一笔拨款" in block


def test_court_memos_block_shows_civ_requests_when_present():
    memo = _interior_memo().model_copy(
        update={
            "budget_request_gold_works": 200.0,
            "budget_request_gold_research": 40.0,
            "proposed_works": [
                WorksRequest(facility=FacilityKind.GRANARY, cell_key="0,0", priority=1)
            ],
            "research_focus_tech": "IRON_WORKING",
            "research_focus_share": 0.25,
        }
    )
    block = render_court_memos_block([SeatResult(SEAT, memo)], limits=advisory_limits())
    assert "所请钱粮：营造 金 200.00，学政 金 40.00" in block
    assert "拟营造：GRANARY@0,0#1" in block
    assert "学政：IRON_WORKING" in block


def test_court_memos_block_marks_unassigned_cell_instead_of_dropping_it():
    # 未知格被校验器置空串后仍会呈给君主：君主得看见内政没把格指对，
    # 而不是看见一行干净的、少了一项的拟营造。
    memo = _interior_memo().model_copy(
        update={
            "proposed_works": [
                WorksRequest(facility=FacilityKind.ROAD, cell_key="", priority=2)
            ],
        }
    )
    block = render_court_memos_block([SeatResult(SEAT, memo)], limits=advisory_limits())
    assert "拟营造：ROAD@未指格#2" in block
