"""§26：CURRENT_DASHBOARD 中的终局计分行。

为什么要把公式写进提示词：只给一个分数，模型无法判断“多占一格”
与“多存一笔钱”孰轻孰重，也就无法把征服换算成可兵目标的收益。
"""
from __future__ import annotations

from pathlib import Path

from app.agents.memories import MemoryStore
from app.agents.prompt_builder import _render_dashboard
from app.agents.state_compiler import compile_decision_package
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.scoring import (
    ECONOMY_DIMINISHING_EXPONENT,
    GOLD_PER_POINT,
    POINTS_PER_HEX,
    compute_scores,
)
from app.scenarios.loader import load_scenario

YAML_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"


def _world() -> WorldState:
    lr = load_scenario(YAML_PATH)
    sim = Simulation(
        id="sim-dash-score",
        scenario_id=lr.scenario.scenario_id,
        current_turn=1,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _dash(country_id: str = "asteria") -> str:
    world = _world()
    pkg = compile_decision_package(
        country_id=country_id, world=world, memory_store=MemoryStore()
    )
    return _render_dashboard(pkg)


def test_dashboard_contains_score_and_formula() -> None:
    text = _dash()
    assert "终局得分：" in text
    assert "计分公式：score = " in text
    assert "领土项" in text and "经济项" in text


def test_formula_is_absolute_not_a_share() -> None:
    """用户要求：不算份额（相对值），也不乘 100。"""
    text = _dash()
    assert "份额" not in text, text
    assert "score = 100" not in text, text
    assert "全世界总量" not in text, text


def test_formula_shows_both_constants() -> None:
    """两个标定常数必须明写，否则模型无从权衡领土与经济。"""
    text = _dash()
    assert str(POINTS_PER_HEX) in text, text
    assert str(GOLD_PER_POINT) in text, text


def test_formula_states_the_hex_to_gold_exchange_rate() -> None:
    """把“一格值多少钱”直接告诉模型，否则它要自己做除法才能权衡打不打。

    经济项是递减收益，所以换算行给的必须是**当前经济规模上的边际值**：
    再攒多少国库金，才抵得上夺下一格的 POINTS_PER_HEX 分。
    写成固定的 POINTS_PER_HEX × GOLD_PER_POINT 就是在骗模型。
    """
    import re

    board = compute_scores(_world())
    me = next(e for e in board.entries if e.country_id == "asteria")
    text = _dash()
    assert "换算：夺下 1 格" in text, text

    expected = (
        (me.economy_points + POINTS_PER_HEX) ** (1.0 / ECONOMY_DIMINISHING_EXPONENT)
    ) * GOLD_PER_POINT - me.economy_value
    m = re.search(r"\+([\d,]+) 国库金", text)
    assert m, text
    shown = float(m.group(1).replace(",", ""))
    assert abs(shown - expected) <= max(2.0, expected * 0.01), (shown, expected, text)


def test_formula_exposes_the_diminishing_exponent() -> None:
    """不写指数，模型看到的就是 4590 / 25 = 49.9 这种自相矛盾的算式。"""
    text = _dash()
    if ECONOMY_DIMINISHING_EXPONENT != 1.0:
        assert f"^{ECONOMY_DIMINISHING_EXPONENT}" in text, text
        assert "递减" in text, text


def test_formula_annotates_current_values_not_just_symbols() -> None:
    """用户要求：公式里的两个数值要备注当前真实数值。"""
    world = _world()
    board = compute_scores(world)
    me = next(e for e in board.entries if e.country_id == "asteria")
    text = _dash("asteria")

    # 领土分项：本国格数与折算出的领土分都要出现
    assert str(me.territory_hexes) in text
    assert f"{me.territory_points:,.1f}" in text or str(me.territory_points) in text
    # 经济分项：国库与粮食的当前值都要出现（千分位分隔符兼容）
    assert f"{me.treasury:,}" in text or str(me.treasury) in text
    assert f"{me.food_stock:,}" in text or str(me.food_stock) in text


def test_score_line_matches_scoreboard_value() -> None:
    """面板上的分数必须与计分引擎一致，不能另算一套。"""
    world = _world()
    board = compute_scores(world)
    me = next(e for e in board.entries if e.country_id == "asteria")
    pkg = compile_decision_package(
        country_id="asteria", world=world, memory_store=MemoryStore()
    )
    assert pkg.dashboard["score"] == round(me.score, 2)
    assert pkg.dashboard["score_rank"] == me.rank
    assert pkg.dashboard["score_territory_hexes"] == me.territory_hexes
    assert pkg.dashboard["score_territory_points"] == round(me.territory_points, 2)
    assert pkg.dashboard["score_economy_points"] == round(me.economy_points, 2)


def test_dashboard_does_not_leak_world_totals() -> None:
    """绝对值制不再需要分母，顺带消掉了份额制的全世界经济总量泄露。"""
    world = _world()
    board = compute_scores(world)
    pkg = compile_decision_package(
        country_id="asteria", world=world, memory_store=MemoryStore()
    )
    assert "score_total_hexes" not in pkg.dashboard
    assert "score_economy_share" not in pkg.dashboard
    text = _render_dashboard(pkg)
    assert f"{board.total_economy:,.0f}" not in text


def test_every_country_gets_a_score_line() -> None:
    world = _world()
    for cid in world.countries:
        pkg = compile_decision_package(
            country_id=cid, world=world, memory_store=MemoryStore()
        )
        assert pkg.dashboard["score"] is not None, cid
        assert "终局得分：" in _render_dashboard(pkg), cid


def test_dashboard_does_not_leak_other_countries_treasury() -> None:
    """§6.6：计分行只能给总量份额，不得逐国披露他国财政真值。"""
    world = _world()
    text = _dash("asteria")
    for cid, other in world.countries.items():
        if cid == "asteria":
            continue
        assert f"{other.treasury:,}" not in text, cid
        assert other.name not in text, cid
