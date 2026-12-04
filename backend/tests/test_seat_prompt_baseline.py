"""五席提示词体量基线（施工文档 B · Commit B0 的 (a) 项）。

为什么 B0 就要测这个
----------------
B1–B4 要往提示词里加东西：内政奏报 10 行→ 13 行（B1）、时代与技术（B2）、
国策与史册（B3）、邦交账（B4）。``prompt_builder.TOTAL_BUDGET`` 当前是 10000 token，
超了就抛 ``PromptBudgetExceeded``。如果不先把「现在占了多少」量出来，那四个 commit
就是在黑暗里往一个不知道边界在哪的盂子里倒水。

**基线只能测，不能背。** 下面每个数字都是在本仓库当场跑出来的，不是从任何文档里抄的；
重测手段与本文件共用同一份夹具（``tests/_court_baseline_fixture.py``），因此
``python3 tools/smoke_seat_prompt.py`` 打印的数与下面的表必然同源。

【自行决断 D-152】断言用 ±5% 带而不是逐字相等
-------------------------------------------------
逐字相等的基线测试在本项目里会变成噪声源：提示词内容依赖
``scenarios/default_world.yaml``，而那个文件在 B 的**禁改清单**上、却在 A 的改动
路径上（A2 还要给 ``hex_cells`` 补 ``cell_state`` 种子）。A 改一个国名就能把 B 的
测试弄红，而这种红不携带任何信息。

而真正要拦的事情——「某个 commit 往提示词里加了一整段」——量级是几百 token，
早就突破了 5%。所以带宽取 5%：对数据微调免疫，对新增段落敏感。

真正的**硬墙**是后半部分不带宽容的那几条：君主总量不得超 ``TOTAL_BUDGET``、
不得发生任何裁剪、必须给文明层留下 ``MIN_CIV_HEADROOM_TOKENS`` 的余量。

沙箱无网，不导入 fastapi 与任何路由模块。
"""
from __future__ import annotations

import pytest

from app.agents.prompt_builder import (
    COURT_MEMOS_BUDGET,
    SECTION_BUDGETS,
    TOTAL_BUDGET,
)
from app.agents.seat_prompt_renderer import render_seat_prompt
from app.agents.tokens import estimate_tokens
from app.domain.court import MINISTER_SEATS, CourtSeat
from tests._court_baseline_fixture import (
    baseline_country_id,
    build_world,
    minister_prompt,
    seat_view,
    monarch_rendered,
)

# ================================================================ 冻结基线
# BASELINE_B0：在 default_world.yaml / asteria / turn=1 上实测（四臣均奉满奏报）。
# 重测：cd backend && PYTHONPATH=. python3 tools/smoke_seat_prompt.py
#
# 改动这张表的唯一合法程序：先跑 smoke 工具拿到新数，同时往 docs/BALANCE_LEDGER.md
# 补一行说明为何变。光改数字不写缘由，等于把护欄拆了。
BASELINE_CHARS: dict[CourtSeat, int] = {
    CourtSeat.WAR_MINISTER: 4603,
    CourtSeat.FINANCE_MINISTER: 4247,
    CourtSeat.FOREIGN_MINISTER: 4855,
    CourtSeat.INTERIOR_MINISTER: 4365,
    CourtSeat.MONARCH: 8626,
}

BASELINE_TOKENS: dict[CourtSeat, int] = {
    CourtSeat.WAR_MINISTER: 2359,
    CourtSeat.FINANCE_MINISTER: 2405,
    CourtSeat.FOREIGN_MINISTER: 2496,
    CourtSeat.INTERIOR_MINISTER: 2404,
    CourtSeat.MONARCH: 4788,
}

BASELINE_COURT_MEMOS_TOKENS: int = 874
"""四臣均有奏报时 ``COURT_MEMOS`` 段的体量。它是君主提示词里浮动最大的一段。"""

BASELINE_TOLERANCE: float = 0.05
"""D-152：±5%。对情境数据微调免疫，对新增整段（百 token 量级）敏感。"""

MIN_CIV_HEADROOM_TOKENS: int = 400
"""[自行决断 D-154] 文明层必须保住的君主提示词余量。

B0 原始实测是 6000 - 4788 = 1212 token；D-230 直接把君主硬预算提到 10000，
当前同一基线余量是 5212。门槛仍为 400，因为它继续充当未来提示增长的最低预警线。
但吃到只剩 400 以下时仍必须停下来
走契约里的超预算救济顺序（删账 → 缩词典 → 重分 SECTION_BUDGETS → 最后才抬
``TOTAL_BUDGET``），而不是等到 ``PromptBudgetExceeded`` 在跑局中炸开。
"""


def _within(actual: int, baseline: int) -> bool:
    return abs(actual - baseline) <= max(1, int(round(baseline * BASELINE_TOLERANCE)))


def _msg(label: str, actual: int, baseline: int) -> str:
    delta = actual - baseline
    pct = (delta / baseline * 100) if baseline else 0.0
    return (
        f"{label}：实测 {actual}，基线 {baseline}（{delta:+d}, {pct:+.1f}%）。"
        "若这是有意为之的变动，跑 tools/smoke_seat_prompt.py 重测，"
        "并同时更新 BASELINE_* 与 docs/BALANCE_LEDGER.md。"
    )


# ================================================================ 四臣基线


@pytest.mark.parametrize("seat", list(MINISTER_SEATS))
def test_minister_prompt_size_stays_on_baseline(seat: CourtSeat) -> None:
    """四臣提示词的字数与 token 数都得待在 ±5% 带内。"""
    world = build_world()
    country_id = baseline_country_id(world)
    system, prompt = minister_prompt(world, seat, country_id)

    assert system == "", "无 system 角色：一切语境进 user"
    chars, tokens = len(prompt), estimate_tokens(prompt)
    assert _within(chars, BASELINE_CHARS[seat]), _msg(
        f"{seat.value} chars", chars, BASELINE_CHARS[seat]
    )
    assert _within(tokens, BASELINE_TOKENS[seat]), _msg(
        f"{seat.value} tokens", tokens, BASELINE_TOKENS[seat]
    )


def test_foreign_is_still_the_tightest_minister_seat() -> None:
    """契约记的是「外务最紧」。若这个次序变了，B1–B4 的预算目标就盯错人了。"""
    world = build_world()
    country_id = baseline_country_id(world)
    measured = {
        seat: estimate_tokens(minister_prompt(world, seat, country_id)[1])
        for seat in MINISTER_SEATS
    }
    assert max(measured, key=lambda s: measured[s]) is CourtSeat.FOREIGN_MINISTER, measured


# ================================================================ 君主基线


def test_monarch_prompt_size_stays_on_baseline() -> None:
    """君主提示词走的是另一条路：``compile_decision_package`` + ``render_prompt``。"""
    world = build_world()
    country_id = baseline_country_id(world)
    rendered, _block = monarch_rendered(world, country_id)

    chars = len(rendered.prompt_text)
    assert _within(chars, BASELINE_CHARS[CourtSeat.MONARCH]), _msg(
        "MONARCH chars", chars, BASELINE_CHARS[CourtSeat.MONARCH]
    )
    assert _within(rendered.total_tokens, BASELINE_TOKENS[CourtSeat.MONARCH]), _msg(
        "MONARCH tokens", rendered.total_tokens, BASELINE_TOKENS[CourtSeat.MONARCH]
    )


def test_court_memos_block_stays_on_baseline() -> None:
    """``COURT_MEMOS`` 单独钉住：它是四臣内容注入君主上下文的唯一入口。"""
    world = build_world()
    country_id = baseline_country_id(world)
    rendered, block = monarch_rendered(world, country_id)

    tokens = estimate_tokens(block)
    assert _within(tokens, BASELINE_COURT_MEMOS_TOKENS), _msg(
        "COURT_MEMOS tokens", tokens, BASELINE_COURT_MEMOS_TOKENS
    )
    assert rendered.section_tokens["COURT_MEMOS"] <= COURT_MEMOS_BUDGET


# ================================================================ 硬墙（不带宽容）


def test_monarch_prompt_never_exceeds_total_budget() -> None:
    """超了就是 ``PromptBudgetExceeded``，跑局中炸。这条没有宽容带。"""
    world = build_world()
    rendered, _ = monarch_rendered(world, baseline_country_id(world))
    assert rendered.total_tokens <= TOTAL_BUDGET


def test_monarch_prompt_is_not_trimmed_at_baseline() -> None:
    """基线状态下**不得发生裁剪**。

    一旦开始裁剪，提示词就已经在静默丢信息（``TRIM_PRIORITY`` 头一个就是 MEMORY，
    而往回记忆正是长局机制的命根子）。这比总量超预算更隘险：它不报错。
    """
    world = build_world()
    rendered, _ = monarch_rendered(world, baseline_country_id(world))
    assert rendered.trimmed_sections == []


def test_civ_layer_headroom_is_still_available() -> None:
    """B1–B4 要往里加段，必须先确认还加得进去。"""
    world = build_world()
    rendered, _ = monarch_rendered(world, baseline_country_id(world))

    headroom = TOTAL_BUDGET - rendered.total_tokens
    assert headroom >= MIN_CIV_HEADROOM_TOKENS, (
        f"君主提示词只剩 {headroom} token 余量（门槛 {MIN_CIV_HEADROOM_TOKENS}）。"
        "先走契约的超预算救济顺序：删账 → 缩词典 → 重分 SECTION_BUDGETS；"
        "抬 TOTAL_BUDGET 是最后手段且需一个决断号。"
    )


def test_every_section_stays_within_its_own_budget() -> None:
    """总量不超不代表单段不超；单段超了会被裁或报错。"""
    world = build_world()
    rendered, _ = monarch_rendered(world, baseline_country_id(world))

    for name, tokens in sorted(rendered.section_tokens.items()):
        budget = SECTION_BUDGETS.get(name, COURT_MEMOS_BUDGET)
        assert tokens <= budget, f"section {name}: {tokens} > {budget}"


def test_monarch_must_not_go_through_the_seat_prompt_renderer() -> None:
    """五席不是一条路。``render_seat_prompt`` 对 MONARCH 直接抛 ``ValueError``。

    这个陷阱是 B0 的 (e) 项改 ``smoke_seat_prompt.py`` 时撞到的：那个工具原本只盖四席，
    把 MONARCH 直接加进四臣循环会立即炸。写成断言以免后人重踩。

    注意得把 view 的编译放在 ``pytest.raises`` **外面**：``compile_court_view`` 自己也会
    对缺 ``advisory_limits`` 的君主抛 ``ValueError``。两个异常同型，包在一起会让本测试
    因错误的理由变绿——B0 当场就踩了这一脚。
    """
    world = build_world()
    view = seat_view(world, CourtSeat.MONARCH, baseline_country_id(world))
    with pytest.raises(ValueError):
        render_seat_prompt(view)
