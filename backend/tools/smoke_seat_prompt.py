"""五席正式提示词冒烟（Commit B0 把四席扩到五席）。

用法（在 backend/ 下）：
    PYTHONPATH=. python3 tools/smoke_seat_prompt.py

验收并集（四臣）：七段骨架、无 system 角色、``<MEMO>`` 字段序与解析器对齐、
护欄段存在、全局地图仍是仪表盘子区块、不伪造 UNKNOWN。
不把某一席的字符数冻死——护欄与地图会让篇幅随场景增长。

【B0 新增】君主席
--------------
君主**不走** ``render_seat_prompt``（那个函数对 MONARCH 直接抛 ``ValueError``），
而是走 ``compile_decision_package`` + ``render_prompt``，并把四臣奏报作为
``court_memos_block`` 注入。因此它没有 ``[BORDER_DASHBOARD]`` 那类席位仪表盘段头，
不能拿四臣那套段序检查去套。

本工具同时是 ``tests/test_seat_prompt_baseline.py`` 里那张体量基线表的**官方重测手段**，
两边共用 ``tests/_court_baseline_fixture.py`` 同一份夹具，所以不会出现「工具说重测得
4900、测试说基线是 4788」这种两边都没错的鸡同鸭讲。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app.agents.memo_parser import MEMO_FIELDS_BY_SEAT  # noqa: E402
from app.agents.prompt_builder import TOTAL_BUDGET  # noqa: E402
from app.agents.prompt_guardrails import prompt_encoding_issues  # noqa: E402
from app.agents.seat_prompt_renderer import (  # noqa: E402
    SEAT_SECTION_ORDER,
    render_seat_prompt,
)
from app.agents.tokens import estimate_tokens  # noqa: E402
from app.domain.court import MINISTER_SEATS, CourtSeat  # noqa: E402
from tests._court_baseline_fixture import (  # noqa: E402
    baseline_country_id,
    build_world,
    court_memos_block,
    minister_prompt,
    seat_view,
    monarch_rendered,
    unknown_limits,
)
from app.agents.court_state_compiler import (  # noqa: E402
    compile_court_view,
    compile_state_facts,
)

HEADINGS = {
    "ROLE": "[ROLE]",
    "OUTPUT_PROTOCOL": "[OUTPUT_PROTOCOL]",
    "MEMORY": "[MEMORY]",
    "DASHBOARD": None,
    "CONSTRAINTS": "[CONSTRAINTS]",
    "QUESTION": "[QUESTION]",
    "REMINDER": "[REMINDER]",
}
DASHBOARD_HEADINGS = {
    CourtSeat.WAR_MINISTER: "[BORDER_DASHBOARD]",
    CourtSeat.FINANCE_MINISTER: "[TREASURY_DASHBOARD]",
    CourtSeat.FOREIGN_MINISTER: "[FOREIGN_DASHBOARD]",
    CourtSeat.INTERIOR_MINISTER: "[HOME_DASHBOARD]",
}
MIN_CIV_HEADROOM_TOKENS = 400  # 与 tests/test_seat_prompt_baseline.py 一致（D-154）


def _check_ministers(world, country_id: str, failures: list[str]) -> None:
    for seat in MINISTER_SEATS:
        system, prompt = minister_prompt(world, seat, country_id)
        tokens = estimate_tokens(prompt)
        print(f"{seat.value}: chars={len(prompt)} tokens={tokens}")
        issues = prompt_encoding_issues(prompt)
        if issues:
            failures.append(f"{seat.value}: 提示词乱码 {issues}")
        if system != "":
            failures.append(f"{seat.value}: system 必须为空串")
        last = -1
        for name in SEAT_SECTION_ORDER:
            heading = (
                DASHBOARD_HEADINGS[seat] if name == "DASHBOARD" else HEADINGS[name]
            )
            assert heading is not None
            # 护欄会点名 [ROLE]/[CONSTRAINTS]/[QUESTION] 等段名，必须匹配独立段头。
            pos = prompt.find(f"\n{heading}\n")
            if pos < 0 and prompt.startswith(f"{heading}\n"):
                pos = 0
            if pos < 0:
                failures.append(f"{seat.value}: 缺少 {name}")
                continue
            if pos <= last:
                failures.append(f"{seat.value}: {name} 段序错乱")
            last = pos
        if "[INSTRUCTION_PRIORITY]" not in prompt or "[DECISION_DISCIPLINE]" not in prompt:
            failures.append(f"{seat.value}: 缺少主提示护欄")
        if prompt.count("【全局地图（公开地形与控制权）】") != 1:
            failures.append(f"{seat.value}: 全局地图必须作为仪表盘子区块出现恰好一次")
        map_pos = prompt.find("【全局地图（公开地形与控制权）】")
        cons_pos = prompt.find("\n[CONSTRAINTS]\n")
        if map_pos < 0 or cons_pos < 0 or map_pos >= cons_pos:
            failures.append(f"{seat.value}: 地图必须出现在独立 [CONSTRAINTS] 段之前")
        if "【你的信念】" not in prompt or "【你的性情】" not in prompt:
            failures.append(f"{seat.value}: 未走真实人格路径")
        for field in MEMO_FIELDS_BY_SEAT[seat]:
            if f"{field}:" not in prompt:
                failures.append(f"{seat.value}: <MEMO> 缺字段 {field}")


def _check_monarch(world, country_id: str, failures: list[str]) -> None:
    """君主席：体量、不被裁剪、文明层余量、四臣奏报已入场。"""
    rendered, block = monarch_rendered(world, country_id)
    print(
        f"{CourtSeat.MONARCH.value}: chars={len(rendered.prompt_text)} "
        f"tokens={rendered.total_tokens} trimmed={rendered.trimmed_sections}"
    )
    print(f"COURT_MEMOS_BLOCK: chars={len(block)} tokens={estimate_tokens(block)}")
    issues = prompt_encoding_issues(rendered.prompt_text)
    if issues:
        failures.append(f"MONARCH: 提示词乱码 {issues}")
    block_issues = prompt_encoding_issues(block)
    if block_issues:
        failures.append(f"COURT_MEMOS: 提示词乱码 {block_issues}")

    if rendered.total_tokens > TOTAL_BUDGET:
        failures.append(
            f"MONARCH: 总量 {rendered.total_tokens} 超 TOTAL_BUDGET {TOTAL_BUDGET}"
        )
    if rendered.trimmed_sections:
        # 裁剪不报错，但它意味着提示词已在静默丢信息（TRIM_PRIORITY 头一个就是 MEMORY）。
        failures.append(f"MONARCH: 基线状态下不得裁剪，实际裁了 {rendered.trimmed_sections}")
    headroom = TOTAL_BUDGET - rendered.total_tokens
    print(f"CIV_HEADROOM: {headroom} tokens（门槛 {MIN_CIV_HEADROOM_TOKENS}）")
    if headroom < MIN_CIV_HEADROOM_TOKENS:
        failures.append(
            f"MONARCH: 文明层余量只剩 {headroom} tokens（门槛 {MIN_CIV_HEADROOM_TOKENS}）"
        )
    if "COURT_MEMOS" not in rendered.section_tokens:
        failures.append("MONARCH: 缺少 COURT_MEMOS 段")
    for seat in MINISTER_SEATS:
        if seat.value not in rendered.prompt_text:
            failures.append(f"MONARCH: 奏报里缺 {seat.value}")

    # 五席不是一条路：把 MONARCH 加进四臣循环会立即炸，这里把它固定下来。
    # view 的编译必须在 try **外面**：``compile_court_view`` 自己也会对缺
    # ``advisory_limits`` 的君主抛 ValueError，包在一起会让这项检查因错误的理由通过。
    monarch_view = seat_view(world, CourtSeat.MONARCH, country_id)
    try:
        render_seat_prompt(monarch_view)
    except ValueError:
        pass
    else:
        failures.append("MONARCH: render_seat_prompt 应对君主抛 ValueError")

    # 段内预算：总量不超不代表单段不超。
    for name, tokens in sorted(rendered.section_tokens.items()):
        print(f"  section {name}: {tokens}")


def main() -> int:
    world = build_world(sim_id="sim-smoke-seat")
    country_id = baseline_country_id(world)
    failures: list[str] = []

    _check_ministers(world, country_id, failures)
    _check_monarch(world, country_id, failures)

    facts = compile_state_facts(country_id=country_id, world=world)
    war_view = compile_court_view(
        seat=CourtSeat.WAR_MINISTER,
        facts=facts,
        world=world,
        court_state=world.courts[facts.country_id],
        advisory_limits=unknown_limits(),
    )
    _, war_prompt = render_seat_prompt(war_view)
    if "未知" not in war_prompt:
        failures.append("UNKNOWN 额度必须渲染为「未知」")

    # 奏报块本身也要能单独渲出来（B4 会往里加邦交账）。
    if not court_memos_block(world, country_id).strip():
        failures.append("COURT_MEMOS 块不得为空")

    if failures:
        print("FAIL")
        for item in failures:
            print(" -", item)
        return 1
    print("OK: 四臣七段齐全、护欄与地图就位；君主未被裁剪且文明层余量充足")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
