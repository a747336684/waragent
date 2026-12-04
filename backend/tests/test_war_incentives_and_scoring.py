"""§26 战争可选性改造：先手反惩罚、宣战不占外交槽、终局计分。

对应 v1.5 机制诊断中的根因 1/2/3（14 回合 56 次决策零宣战）。
"""
from __future__ import annotations

from pathlib import Path

from app.agents.state_compiler import build_legal_actions
from app.domain.world import WorldState
from app.engine.scoring import (
    FOOD_GOLD_VALUE,
    GOLD_PER_POINT,
    POINTS_PER_HEX,
    compute_scores,
    score_of,
)
from app.scenarios.loader import load_scenario

YAML_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"


def _world() -> WorldState:
    from app.domain.models import Simulation

    lr = load_scenario(YAML_PATH)
    sim = Simulation(
        id="sim-war-scoring",
        scenario_id=lr.scenario.scenario_id,
        current_turn=1,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    world = WorldState.from_scenario(sim, lr.scenario)
    # v1.20 step 1: the shipped scenario now sets hex_warfare: true.
    # The cases in this module pin the legacy region-level contract, so keep
    # them on the region path explicitly instead of inheriting the default.
    world.hex_warfare = False
    return world


# ------------------------------------------------------------ §26.1 先手反惩罚
def test_peacetime_offers_attack_actions_against_neighbours() -> None:
    """和平期必须能看到进攻选项。

    修复前 _pruned_attack_targets 要求目标控制国已是敌国，和平期恒为空，
    PROBE/ASSAULT/BREAKTHROUGH 从和平态根本不可达——模型根本无从开战。
    """
    world = _world()
    la = build_legal_actions("asteria", world)
    names = {name for name, _ in la.main_military}
    assert {"PROBE", "ASSAULT", "BREAKTHROUGH"} <= names, f"和平期仍无进攻选项: {names}"


def test_peacetime_attack_targets_are_real_neighbour_regions() -> None:
    world = _world()
    la = build_legal_actions("asteria", world)
    targets = dict(la.main_military)["ASSAULT"]
    assert targets, "进攻目标不得为空"
    mine = {r.id for r in world.regions.values() if r.controller_country_id == "asteria"}
    for t in targets:
        region = world.regions[t]
        assert region.controller_country_id != "asteria", "不得把自己的地区列为进攻目标"
        assert any(nb in mine for nb in region.neighbors), f"{t} 并不与本国接壤"


def test_attacking_non_enemy_requires_same_turn_declare_war() -> None:
    """无宣战的裸进攻仍应被拒；带宣战的突袭应放行。"""
    from app.agents.action_validator import ValidationContext, _declared_war_targets

    world = _world()
    ctx = ValidationContext(world=world, country_id="asteria")
    assert "draken" not in ctx.enemy_country_ids(), "前提：开局时并未交战"

    class _D:
        def __init__(self, action, target):
            self.action, self.target = action, target

    class _P:
        def __init__(self, dips):
            self.diplomatic = dips

    assert _declared_war_targets(_P([])) == set()
    assert _declared_war_targets(_P([_D("DECLARE_WAR", "draken")])) == {"draken"}
    # 密信不应被误认为宣战
    assert _declared_war_targets(_P([_D("SEND_SECRET_MESSAGE", "draken")])) == set()


# ------------------------------------------------------------ §26.2 宣战不占外交槽
def test_declare_war_does_not_consume_the_two_diplomatic_slots() -> None:
    from app.agents.action_validator import (
        ValidationContext,
        ValidationFailure,
        _validate_diplomatic,
    )

    world = _world()
    ctx = ValidationContext(world=world, country_id="asteria")

    class _D:
        def __init__(self, action, target, content="TAKE_REGION"):
            self.action, self.target, self.content = action, target, content
            self.raw = f"{action} | {target} | {content}"

    class _P:
        def __init__(self, dips):
            self.diplomatic = dips

    # 两个常规外交 + 一个宣战 = 3 行，旧规则会报 TOO_MANY，新规则应放行。
    parsed = _P([
        _D("SEND_SECRET_MESSAGE", "borealis", "密谈"),
        _D("PROPOSE_TRADE", "calidor", "通商"),
        _D("DECLARE_WAR", "draken", "TAKE_REGION"),
    ])
    cmds = _validate_diplomatic(parsed, ctx)
    actions = {c.action.value for c in cmds}
    assert "DECLARE_WAR" in actions, "宣战应当能与两个常规外交并存"

    # 但三个普通外交仍然超额。
    too_many = _P([
        _D("SEND_SECRET_MESSAGE", "borealis", "a"),
        _D("PROPOSE_TRADE", "calidor", "b"),
        _D("PROPOSE_ALLIANCE", "draken", "c"),
    ])
    try:
        _validate_diplomatic(too_many, ctx)
    except ValidationFailure:
        pass
    else:
        raise AssertionError("三个常规外交动作应仍被拒")


# ------------------------------------------------------------ §26.3 终局计分
def test_score_is_absolute_and_rank_is_dense() -> None:
    """绝对值计分：分数只取决于自己的格数与家底，不再归一化到 100。"""
    board = compute_scores(_world())
    assert board.entries, "计分榜不得为空"
    for e in board.entries:
        expected = score_of(e.territory_hexes, e.treasury, e.food_stock)
        assert abs(e.score - expected) < 1e-9, e.country_id
        assert abs(e.score - (e.territory_points + e.economy_points)) < 1e-9
    assert [e.rank for e in board.entries] == list(range(1, len(board.entries) + 1))
    # 降序
    scores = [e.score for e in board.entries]
    assert scores == sorted(scores, reverse=True)


def test_territory_is_counted_in_hexes_not_regions() -> None:
    """领土必须按六边形格数，这是六边形第一次具备机制意义。"""
    world = _world()
    board = compute_scores(world)
    for e in board.entries:
        assert e.territory_hexes > e.regions_controlled, (
            f"{e.country_id} 的格数 {e.territory_hexes} 应远大于地区数 {e.regions_controlled}"
        )
    # 默认世界 24 地区 x 7 格 = 168
    assert board.total_hexes == 168, board.total_hexes


def test_conquering_a_region_transfers_score() -> None:
    """占领必须立刻转化为分数，否则打下来也没有收益，战争依旧不划算。"""
    world = _world()
    before = {e.country_id: e.score for e in compute_scores(world).entries}

    victim = next(r for r in world.regions.values() if r.controller_country_id == "draken")
    victim.controller_country_id = "asteria"  # 实际控制易主

    after = {e.country_id: e.score for e in compute_scores(world).entries}
    assert after["asteria"] > before["asteria"], "占领方应加分"
    assert after["draken"] < before["draken"], "被占领方应失分"


def test_economy_combines_treasury_and_food() -> None:
    world = _world()
    board = compute_scores(world)
    entry = next(e for e in board.entries if e.country_id == "asteria")
    c = world.countries["asteria"]
    assert entry.economy_value == c.treasury + FOOD_GOLD_VALUE * c.food_stock

    # 粮食增加应提升分数（粮食不能是无关变量）
    before = next(e for e in compute_scores(world).entries if e.country_id == "asteria").score
    world.countries["asteria"].food_stock += 5000
    after = next(e for e in compute_scores(world).entries if e.country_id == "asteria").score
    assert after > before


def test_territory_outweighs_economy_at_scenario_start() -> None:
    """绝对值制下没有显式权重，权重意图靠两个常数的标定体现。

    开局时领土分必须压过经济分，否则「囤钱不打仗」又会变成最优解。
    """
    board = compute_scores(_world())
    terr = sum(e.territory_points for e in board.entries)
    econ = sum(e.economy_points for e in board.entries)
    assert terr > econ, f"开局领土分 {terr} 应压过经济分 {econ}"


def test_one_hex_is_worth_a_meaningful_pile_of_gold() -> None:
    """夺下一格的价值必须大到值得为它开战，但不至于让经济变成无关变量。"""
    gold_per_hex = POINTS_PER_HEX * GOLD_PER_POINT
    assert gold_per_hex == 250.0
    # 一格 ≈ 默认国库（1300~3000）的一成左右，量级合理
    assert 100.0 <= gold_per_hex <= 600.0


def test_score_does_not_depend_on_rivals_wealth() -> None:
    """绝对值制的核心好处：别国变穷不会让自己凭空加分。

    份额制下“烧毁对手的粮仓”等价于给自己加分，会鼓励纯破坏行为。
    """
    world = _world()
    before = next(e for e in compute_scores(world).entries if e.country_id == "asteria").score
    for cid, c in world.countries.items():
        if cid != "asteria":
            c.treasury = 0
            c.food_stock = 0
    after = next(e for e in compute_scores(world).entries if e.country_id == "asteria").score
    assert after == before, "本国分数不应因他国变穷而变化"


def test_country_wiped_off_the_map_is_marked_not_alive() -> None:
    world = _world()
    for r in world.regions.values():
        if r.controller_country_id == "draken":
            r.controller_country_id = "asteria"
    board = compute_scores(world)
    draken = next(e for e in board.entries if e.country_id == "draken")
    assert draken.alive is False
    assert draken.territory_hexes == 0


# --------------------------------------------- §27.9 启用格层后按格计分

def _entry(world, cid: str):
    return next(e for e in compute_scores(world).entries if e.country_id == cid)


def test_scoring_ignores_partial_hex_control_when_hex_warfare_off() -> None:
    """未启用六边形战争时保持旧口径（整区归属），保证零行为变化。"""
    world = _world()
    assert world.hex_warfare is False
    before = _entry(world, "asteria").territory_hexes
    for cell in list(world.hex_grid.values())[:5]:
        if cell.controller_country_id == "asteria":
            cell.controller_country_id = "borealis"
    assert _entry(world, "asteria").territory_hexes == before


def test_scoring_counts_actual_hexes_when_hex_warfare_on() -> None:
    """启用后领土分按真实控制格数计，半占的地区不再整区归一人。"""
    world = _world()
    world.hex_warfare = True
    total_cells = len(world.hex_grid)

    for cid in world.countries:
        entry = _entry(world, cid)
        owned = sum(
            1 for c in world.hex_grid.values() if c.controller_country_id == cid
        )
        assert entry.territory_hexes == owned

    board = compute_scores(world)
    assert sum(e.territory_hexes for e in board.entries) == total_cells

    # 把 asteria 的 3 个格子划给 borealis（不动 Region 控制权）
    flipped = [
        c for c in world.hex_grid.values() if c.controller_country_id == "asteria"
    ][:3]
    ast_before = _entry(world, "asteria").territory_hexes
    bor_before = _entry(world, "borealis").territory_hexes
    for c in flipped:
        c.controller_country_id = "borealis"

    assert _entry(world, "asteria").territory_hexes == ast_before - 3
    assert _entry(world, "borealis").territory_hexes == bor_before + 3
    assert sum(e.territory_hexes for e in compute_scores(world).entries) == total_cells


def test_hex_scoring_falls_back_to_regions_when_grid_missing() -> None:
    """旧存档：开关开着但没有格数据时，必须回退到按 Region 计分而不是归零。"""
    world = _world()
    baseline = _entry(world, "asteria").territory_hexes
    world.hex_warfare = True
    world.hex_grid.clear()
    assert _entry(world, "asteria").territory_hexes == baseline
