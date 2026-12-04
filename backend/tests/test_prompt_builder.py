"""逐字模板与预算硬限（§11.24）；模板包含 DECISION 块，无精确数字；裁剪后仍超 -> PromptBudgetExceeded。"""
from __future__ import annotations

import os
import re

import pytest

from app.agents.errors import PromptBudgetExceeded
from app.agents.memories import MemoryStore
from app.agents.prompt_builder import TOTAL_BUDGET, render_prompt
from app.agents.state_compiler import compile_decision_package
from app.agents.tokens import estimate_tokens
from app.domain.enums import SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)


def _pkg_for(country_id: str, *, changes=(), memories=None):
    lr = load_scenario(SCENARIO_PATH)
    sim = Simulation(
        id="sim-p", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=1,
        max_turns=lr.scenario.max_turns or 50, random_seed=lr.scenario.random_seed,
    )
    world = WorldState.from_scenario(sim, lr.scenario)
    ms = MemoryStore()
    if memories:
        for i, text in enumerate(memories):
            ms.write_from_event(
                country_id=country_id, event_type="war.declared",
                turn=1, source_event_id=f"e-{i}",
                template_vars={"a": country_id, "b": "bor", "casus_belli": text},
            )
    return compile_decision_package(
        country_id=country_id, world=world, memory_store=ms,
        changes_last_turn=changes,
    )


def test_prompt_contains_output_protocol_decision_block_verbatim():
    pkg = _pkg_for(country_id="asteria")
    r = render_prompt(pkg)
    assert "<DECISION>" in r.prompt_text
    assert "</DECISION>" in r.prompt_text
    for k in [
        "ASSESSMENT:", "STRATEGIC_GOAL:",
        "MAIN_ACTION_1:", "TARGET_1:", "PARAMETERS_1: commitment=",
        "MAIN_ACTION_2:", "TARGET_2:", "PARAMETERS_2: commitment=",
        "MAIN_ACTION_3:", "TARGET_3:", "PARAMETERS_3: commitment=",
        "DIPLOMATIC_ACTION_1:", "DIPLOMATIC_ACTION_2:", "PUBLIC_MESSAGE:",
    ]:
        assert k in r.prompt_text, f"OUTPUT_PROTOCOL missing '{k}'"


def test_single_message_delivery_carries_role_and_protocol_first():
    """§6.5：兼容接口不支持 system 角色，身份与协议必须在同一条消息里且前置。"""
    pkg = _pkg_for(country_id="asteria")
    r = render_prompt(pkg)
    assert r.system == "", "system 段必须为空，否则内容会被兼容接口丢弃"
    assert r.user == r.prompt_text
    assert r.prompt_text.startswith("[ROLE]")
    i_role = r.prompt_text.find("[ROLE]")
    i_proto = r.prompt_text.find("[OUTPUT_PROTOCOL]")
    i_dash = r.prompt_text.find("[CURRENT_DASHBOARD]")
    # OUTPUT_PROTOCOL 正文会引用「[LEGAL_ACTIONS]」字样，取最后一次出现才是真实小节标题
    i_legal = r.prompt_text.rfind("[LEGAL_ACTIONS]")
    i_tail = r.prompt_text.rfind("[REMINDER]")
    assert 0 == i_role < i_proto < i_dash < i_legal < i_tail
    # 末尾极简格式提醒必须存在
    assert "<DECISION>" in r.prompt_text[i_tail:]


def test_prompt_within_total_budget_and_per_section_caps():
    pkg = _pkg_for(country_id="asteria")
    r = render_prompt(pkg)
    assert r.total_tokens <= TOTAL_BUDGET, r.section_tokens
    from app.agents.prompt_builder import SECTION_BUDGETS
    for name, cap in SECTION_BUDGETS.items():
        assert r.section_tokens[name] <= cap, (name, r.section_tokens[name], cap)


def test_prompt_snapshot_headings_are_verbatim():
    pkg = _pkg_for(country_id="asteria")
    r = render_prompt(pkg)
    blob = r.prompt_text
    for h in [
        "[ROLE]", "[MEMORY]", "[CURRENT_DASHBOARD]", "[ACTIVE_RELATIONS]",
        "[WAR_SITUATION]", "[CHANGES_SINCE_LAST_TURN]", "[ACTIVE_COMMITMENTS]",
        "[LEGAL_ACTIONS]", "[OUTPUT_PROTOCOL]",
    ]:
        assert h in blob, f"missing verbatim heading {h}"


def test_dashboard_uses_own_exact_numbers_matching_world_state():
    """§6.6：本国指标必须是精确数字，与世界状态一致（档位词只作注释）。"""
    lr = load_scenario(SCENARIO_PATH)
    sim = Simulation(
        id="sim-p", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=1,
        max_turns=lr.scenario.max_turns or 50, random_seed=lr.scenario.random_seed,
    )
    world = WorldState.from_scenario(sim, lr.scenario)
    country = world.countries["asteria"]
    pkg = compile_decision_package(
        country_id="asteria", world=world, memory_store=MemoryStore(),
        changes_last_turn=(),
    )
    r = render_prompt(pkg)
    dashboard_text = r.sections["CURRENT_DASHBOARD"]
    assert f"{country.treasury:,}" in dashboard_text, dashboard_text
    assert f"{country.food_stock:,}" in dashboard_text, dashboard_text
    assert f"{country.manpower_available:,}" in dashboard_text, dashboard_text
    assert f"{country.manpower_mobilized:,}" in dashboard_text, dashboard_text
    assert f"{country.stability:.2f}" in dashboard_text, dashboard_text
    assert f"{country.war_exhaustion:.2f}" in dashboard_text, dashboard_text
    # 档位词仍然作为注释保留
    assert "（" in dashboard_text and "）" in dashboard_text


def test_other_countries_never_get_exact_numbers_in_prompt():
    """§6.6：他国真值仍禁止进入提示词（只能档位/区间）。"""
    lr = load_scenario(SCENARIO_PATH)
    sim = Simulation(
        id="sim-p", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=1,
        max_turns=lr.scenario.max_turns or 50, random_seed=lr.scenario.random_seed,
    )
    world = WorldState.from_scenario(sim, lr.scenario)
    pkg = compile_decision_package(
        country_id="asteria", world=world, memory_store=MemoryStore(),
        changes_last_turn=(),
    )
    relations_text = render_prompt(pkg).sections["ACTIVE_RELATIONS"]
    own = world.countries["asteria"]
    own_values = {own.treasury, own.food_stock, own.manpower_available,
                  own.manpower_mobilized}
    for cid, c in world.countries.items():
        if cid == "asteria":
            continue
        for value in (c.treasury, c.food_stock, c.manpower_available,
                      c.manpower_mobilized):
            if value >= 100 and value not in own_values:
                assert str(value) not in relations_text, (cid, value)
                assert f"{value:,}" not in relations_text, (cid, value)


def test_over_budget_after_trim_raises():
    pkg = _pkg_for(country_id="asteria")
    # 人为将 ROLE 长度吹到超预算
    from dataclasses import replace
    inflated_goals = ["英雄主义 " * 200] * 12
    pkg.advisories = inflated_goals
    pkg.discouraged_actions = inflated_goals
    with pytest.raises(PromptBudgetExceeded) as exc:
        render_prompt(pkg)
    assert exc.value.budget == TOTAL_BUDGET


def test_live_court_full_text_fits_at_10000_without_reformatting():
    """D-230：长字段朝议必须逐字保留，禁止合并合法动作或截短奏报。"""
    from dataclasses import replace

    from app.agents.state_compiler import LegalActionSet

    pkg = _pkg_for(
        country_id="asteria",
        changes=[f"第{i}条变化：" + "边境商路与工程状态持续变化" * 12 for i in range(12)],
    )
    targets = ["(-2,-2)", "(-1,-3)", "(0,-4)"]
    fronts = ["(-4,-2)", "(-3,-2)", "(-2,-2)", "(-1,-2)", "(0,-2)", "(1,-2)"]
    countries = ["borealis", "calidor", "draken"]
    actions = LegalActionSet(
        main_military=[
            ("PROBE", targets),
            ("ASSAULT", targets),
            ("BREAKTHROUGH", targets),
            ("FORTIFY", ["(-4,-1)", "(-3,-1)", "(-2,-1)"]),
            ("REINFORCE_FRONT", fronts),
            ("RECON", fronts),
            ("RAID_SUPPLY", fronts[:5]),
            ("WITHDRAW", fronts[:5]),
            ("BLOCKADE", ["route-a", "route-b", "route-c"]),
            ("MOBILIZE", []),
            ("HOLD", []),
        ],
        diplomatic=[
            ("SEND_PUBLIC_MESSAGE", countries),
            ("SEND_SECRET_MESSAGE", countries),
            ("PROPOSE_ALLIANCE", countries),
            ("PROPOSE_NON_AGGRESSION", countries),
            ("PROPOSE_TRADE", countries),
            ("DECLARE_WAR", countries),
            ("PROPOSE_PEACE", countries),
            ("CALL_TO_ARMS", countries),
            ("NONE", []),
        ],
        attack_target_owners=[
            "(-2,-2) 属于 borealis（已交战，可直接进攻）",
            "(-1,-3) 属于 calidor（尚未交战，需在同一决策里对 calidor DECLARE_WAR 才能打）",
            "(0,-4) 属于 draken（尚未交战，需在同一决策里对 draken DECLARE_WAR 才能打）",
        ],
        hex_mode=True,
        blockade_target_notes=[
            "route-a｜贸易对 asteria|borealis｜最近可封锁格 -1,-2｜现状 OPEN",
            "route-b｜贸易对 asteria|draken｜最近可封锁格 -1,-2｜现状 OPEN",
            "route-c｜贸易对 borealis|draken｜最近可封锁格 -1,-2｜现状 OPEN",
        ],
    )
    pkg = replace(
        pkg,
        legal_actions=actions,
        commitments=[
            "ALLIANCE 与 borealis",
            "NON_AGGRESSION 与 calidor",
            "TRADE 与 draken",
        ],
    )

    narrative = "国家长远利益与当前风险必须同时衡量"

    def fill(limit: int) -> str:
        return (narrative * (limit // len(narrative) + 1))[:limit]

    memo_lines = ["[COURT_MEMOS]", "今日朝议，四席奏报如下。"]
    for index, seat in enumerate(("军务大臣", "财政大臣", "外务大臣", "内政大臣"), 1):
        memo_lines.extend(
            [
                "",
                f"第{index}席 · {seat}（信任：中等｜急迫度：5）",
                "主张：" + fill(40),
                "判断：" + fill(120),
                "所请或所限·机器额度：gold=0 | manpower=0 | food=0 | action=HOLD",
                "若不采纳：" + fill(80),
                "呈君之言：" + fill(120),
                "回读：" + fill(80),
            ]
        )
    memo_lines.extend(
        [
            "",
            "【两条咨询线】",
            "财政线：金 0｜兵 0｜粮 0",
            "内政线：可征 0｜稳定损耗 0",
            "",
            "以上是四席之言。你可以采纳、可以驳回，也可以自行另作打算；但必须说明理由。",
        ]
    )
    court_block = "\n".join(memo_lines)

    rendered = render_prompt(pkg, court_memos_block=court_block)
    assert TOTAL_BUDGET == 10_000
    assert rendered.total_tokens <= TOTAL_BUDGET
    assert estimate_tokens(rendered.prompt_text) <= TOTAL_BUDGET
    assert rendered.sections["COURT_MEMOS"] == court_block
    assert "…" not in rendered.sections["COURT_MEMOS"]
    legal = rendered.sections["LEGAL_ACTIONS"]
    assert "同目标动作合并展示" not in legal
    joined_targets = ", ".join(targets)
    assert f"- PROBE: {joined_targets}" in legal
    assert f"- ASSAULT: {joined_targets}" in legal
    assert f"- BREAKTHROUGH: {joined_targets}" in legal
    for action in [x[0] for x in actions.main_military + actions.diplomatic]:
        assert action in legal
    for target in targets + fronts + countries + ["route-a", "route-b", "route-c"]:
        assert target in legal
    for seat in ("军务大臣", "财政大臣", "外务大臣", "内政大臣"):
        assert seat in rendered.sections["COURT_MEMOS"]
    assert rendered.sections["COURT_MEMOS"].count("所请或所限·机器额度") == 4

def test_prompt_never_leaks_battle_multipliers_or_casualty_percentages():
    pkg = _pkg_for(country_id="asteria")
    r = render_prompt(pkg)
    text = r.prompt_text
    forbidden_terms = [
        "quality_factor", "terrain_factor", "fortification_factor",
        "combat_score", "seeded_random", "surprise_bonus", "posture_factor",
        "intelligence_factor", "casualty",
    ]
    for term in forbidden_terms:
        assert term not in text, f"prompt 泄露了 {term!r}"
    # §6.6：本国自身累计伤亡是本国已知信息，允许出现；
    # 但不得出现敌方伤亡，也不得出现胜率/倍率口径。
    for term in ["敌方伤亡", "对手伤亡", "胜率", "倍率"]:
        wars_text = r.sections["WAR_SITUATION"]
        assert term not in wars_text, (term, wars_text)


# ---------------------------------------- 11.24 / 11.29 persona-band tests
from app.agents.prompt_builder import _render_role
from app.agents.state_compiler import DecisionPackage
from tests._step8_helpers import country as _mk_country
import re

def _minimal_pkg(risk, aggr, honor):
    """Build a minimal DecisionPackage for role-render tests."""
    from app.agents.state_compiler import LegalActionSet
    return DecisionPackage(
        country_id="a", turn=3, max_turns=50, country_name="Asteria",
        persona={"risk_tolerance": risk, "diplomatic_style": "pragmatic",
                 "aggression": aggr, "honor_commitments": honor},
        advisories=["优先保障首都安全"], discouraged_actions=["不建议多线作战"],
        memory_lines=[],
        dashboard={
            "turn": 3, "max_turns": 50,
            "treasury_band": "中等", "income_band": "偏低", "food_band": "中等",
            "industry_band": "较高", "stability_band": "中等", "exhaustion_band": "很低",
            "government_status_text": "稳定", "reserve_band": "尚可",
            "mobilized_band": "吃紧", "flags": [],
            # §6.6：本国精确数值
            "treasury": 800, "income_per_turn": 0, "food_stock": 800,
            "industry": 0.6, "stability": 0.6, "war_exhaustion": 0.0,
            "diplomatic_reputation": 0.6,
            "manpower_available": 6000, "manpower_mobilized": 500,
            "military_quality": 0.6, "logistics_capacity": 1.2,
            "readiness": 0.55, "morale": 0.6,
        },
        relations=[], wars=[], changes=[], commitments=[],
        legal_actions=LegalActionSet(main_military=[], diplomatic=[]),
        commitment_ranges={},
    )


def test_role_shows_exact_persona_values_with_band_comment():
    """§6.6：persona 是本国自知项，必须给精确系数，档位词仅作注释。"""
    text = _render_role(_minimal_pkg(risk=0.72, aggr=0.35, honor=0.90))
    assert "0.72" in text, text
    assert "0.35" in text, text
    assert "0.90" in text, text
    # 数字后紧跟档位注释
    assert re.search(r"0\.72 · \S+", text), text


def test_role_band_words_present():
    """11.24/0.05 分段修订：人格属性以「精确系数 · 命名档位」呈现。"""
    text = _render_role(_minimal_pkg(risk=0.80, aggr=0.80, honor=0.30))
    # 每个浮点人格属性都必须带【属性 系数 · 命名档位】注释
    for attr in ("风险偏好", "侵略倾向", "重诺程度"):
        assert re.search(rf"【{attr} \d\.\d+ · \S+】", text), (
            f"ROLE 缺少命名档位注释：{attr}"
        )
