"""A3 人口层：增长、饥荒、迁徙、战损，加两条防跳世界污染的看门测试（文档 A §七）。"""
from __future__ import annotations

from pathlib import Path

from app.domain import civ
from app.domain.enums import Terrain
from app.domain.models import Simulation
from app.domain.modifiers import reset_registries, turn_modifiers
from app.domain.ruleset import Ruleset, load_ruleset_by_id
from app.domain.world import WorldState
from app.engine import economy, population
from app.engine.civ_world_hooks import apply_population_turn, apply_war_damage
from app.scenarios.loader import load_scenario, load_scenario_dict

YAML_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"


def _sim(sid: str) -> Simulation:
    return Simulation(
        id=sid,
        scenario_id="default",
        current_turn=0,
        max_turns=10,
        random_seed=42,
    )


def _world_on(sid: str) -> WorldState:
    raw = load_scenario(YAML_PATH).scenario.model_dump(mode="json")
    raw["ruleset_id"] = "classical"
    return WorldState.from_scenario(_sim(sid), load_scenario_dict(raw).scenario)


def _world_off(sid: str) -> WorldState:
    return WorldState.from_scenario(_sim(sid), load_scenario(YAML_PATH).scenario)


def _fresh() -> None:
    """每个用例起手都把三张表清空。

    ``reset_registries()`` 刻意不清人口层的寄存：domain 不得反向依赖 engine
    （§2.3），所以这一下得由夹具自己做。
    """
    reset_registries()
    population.reset_population_state()
    civ._RULESET_CACHE.pop("classical", None)


def _install(spec: dict) -> None:
    """往规则包缓存里塞一份填好数的 ``classical``。

    不落盘写 fixture 目录：``_ruleset_of()`` 走的是默认根目录，非默认根下的
    fixture 根本到不了。而把带数值的假规则包落到 ``scenarios/rulesets/`` 里，
    会让 A6 的标定工作面对一份不知道该不该信的数。
    """
    civ._RULESET_CACHE["classical"] = Ruleset.model_validate(
        {
            "ruleset_id": "classical",
            "turn_span_years": 1.0,
            "works_grant_factor_adopted": 1.0,
            "works_grant_factor_partial": 0.5,
            "population": spec,
        }
    )


def _total_pop(world: WorldState) -> int:
    return sum(s.population for s in world.cell_state.values())


def _impact(events, event_type: str, key: str) -> int:
    return sum(
        int(e.numeric_impact.get(key, 0)) for e in events if e.type == event_type
    )


# ------------------------------------------------------------------ A6 发行标定
def test_classical_population_block_is_fully_calibrated_in_a6() -> None:
    spec = load_ruleset_by_id("classical").population
    assert spec.base_growth_per_year == 0.03
    assert spec.food_per_capita_per_year == 0.01
    assert spec.unrest_growth_penalty == 0.80
    assert spec.famine_loss_max_per_year == 0.12
    assert spec.migration_share == 0.40
    assert spec.war_loss_per_year == 0.08
    assert set(spec.cap_per_terrain) == set(Terrain)
    assert all(v is not None and v > 0.0 for v in spec.cap_per_terrain.values())


def test_population_layer_is_a_noop_while_numbers_are_unset() -> None:
    _fresh()
    _install({})
    world = _world_on("noop")
    before = {k: s.population for k, s in world.cell_state.items()}
    assert apply_population_turn(world, 1) == []
    assert {k: s.population for k, s in world.cell_state.items()} == before


def test_hooks_stay_silent_when_the_ruleset_is_off() -> None:
    _fresh()
    world = _world_off("off")
    assert apply_population_turn(world, 1) == []
    assert apply_war_damage(world, 1) == []
    assert world.cell_state == {}


# ------------------------------------------------------------------ §7.1 增长与承载
def test_growth_happens_and_stops_at_capacity() -> None:
    _fresh()
    _install({"base_growth_per_year": 0.10})
    world = _world_on("grow")
    before = _total_pop(world)
    events = apply_population_turn(world, 1)
    assert _total_pop(world) > before
    assert _impact(events, population.GROWTH_EVENT_TYPE, "growth") > 0

    # 同样的增长率，但承载上限压到 1 人 → 拥挤率 1.0 → 一个人也不长。
    _fresh()
    _install(
        {
            "base_growth_per_year": 0.10,
            "cap_per_terrain": {t.value: 1.0 for t in Terrain},
        }
    )
    capped = _world_on("cap")
    before_capped = _total_pop(capped)
    apply_population_turn(capped, 1)
    assert _total_pop(capped) == before_capped


def test_unrest_drags_growth_down() -> None:
    _fresh()
    _install({"base_growth_per_year": 0.10, "unrest_growth_penalty": 1.0})
    calm = _world_on("calm")
    before_calm = _total_pop(calm)
    apply_population_turn(calm, 1)
    calm_growth = _total_pop(calm) - before_calm

    _fresh()
    _install({"base_growth_per_year": 0.10, "unrest_growth_penalty": 1.0})
    angry = _world_on("angry")
    for state in angry.cell_state.values():
        state.unrest = 1.0
    before_angry = _total_pop(angry)
    apply_population_turn(angry, 1)
    assert _total_pop(angry) - before_angry == 0
    assert calm_growth > 0


# ------------------------------------------------------------------ §7.3 守恒与迁徙
def _starve(world: WorldState, country_ids: set[str] | None = None) -> None:
    """把指定国（缺省全图）的格产粮与粮仓归零，造一场确定的饥荒。"""
    from app.domain.civ import refresh_region_aggregates

    for key, state in world.cell_state.items():
        cell = world.hex_grid.get(key)
        if cell is None:
            continue
        if country_ids is None or cell.controller_country_id in country_ids:
            state.base_yields.food = 0.0
    for cid, country in world.countries.items():
        if country_ids is None or cid in country_ids:
            country.food_stock = 0
    refresh_region_aggregates(world)


def test_population_change_equals_growth_minus_deaths() -> None:
    """§7.3 的守恒测试：全图人口变化 == 增长量 − 死亡量。

    迁徙是内部转移，不得凭空造人也不得凭空少人；这条就是盯它的。
    """
    _fresh()
    _install(
        {
            "base_growth_per_year": 0.05,
            "famine_loss_max_per_year": 0.10,
            "migration_share": 0.5,
        }
    )
    world = _world_on("cons")
    _starve(world)
    before = _total_pop(world)
    events = apply_population_turn(world, 1)
    growth = _impact(events, population.GROWTH_EVENT_TYPE, "growth")
    deaths = _impact(events, population.FAMINE_LOSS_EVENT_TYPE, "deaths")
    assert deaths > 0
    assert _total_pop(world) - before == growth - deaths


def test_migration_crosses_borders_and_conserves_people() -> None:
    _fresh()
    _install({"famine_loss_max_per_year": 0.20, "migration_share": 1.0})
    world = _world_on("mig")
    hungry = sorted(world.countries)[0]
    _starve(world, {hungry})
    before = _total_pop(world)
    events = apply_population_turn(world, 1)
    migrated = _impact(events, population.MIGRATION_EVENT_TYPE, "migrated")
    deaths = _impact(events, population.FAMINE_LOSS_EVENT_TYPE, "deaths")
    assert migrated > 0, "应当有人逃向缺口更小的邻格"
    assert _total_pop(world) - before == -deaths


def test_migration_is_deterministic() -> None:
    """源格按 cell_key 升序、目标格按（缺口升序, cell_key 升序）——顺序定死。"""
    runs = []
    for sid in ("det1", "det2"):
        _fresh()
        _install({"famine_loss_max_per_year": 0.20, "migration_share": 1.0})
        world = _world_on(sid)
        _starve(world, {sorted(world.countries)[0]})
        apply_population_turn(world, 1)
        runs.append({k: s.population for k, s in world.cell_state.items()})
    assert runs[0] == runs[1]


# ------------------------------------------------------------------ §7.3 同源与反向扫描
def test_economy_consumes_the_shortfall_the_population_layer_stored() -> None:
    """缺口一处算出，``economy`` 只消费（四项同源）。

    手工存一个缺口，而该国粮食实际是充裕的：如果 ``economy`` 还在自己重算，
    它会算出 0 而不扣 stability，这条就会红。
    """
    _fresh()
    _install({"famine_loss_max_per_year": 0.10})
    world = _world_on("consume")
    cid = sorted(world.countries)[0]
    before = world.countries[cid].stability
    population._store_shortfalls(world, 7, {cid: 0.5})
    economy.apply_upkeep(world, 7)
    assert world.countries[cid].stability < before


def test_each_world_gets_its_own_shortfall_row() -> None:
    """决策副本不得读到权威世界的系数（D-139，与 D-137 同构）。"""
    _fresh()
    world = _world_on("row")
    other = _world_on("row")  # 同一个 sim id，不同对象
    population._store_shortfalls(world, 4, {"A": 0.5})
    assert population.stored_shortfall(world, 4, "A") == 0.5
    assert population.stored_shortfall(other, 4, "A") is None
    assert population.stored_shortfall(world, 5, "A") is None


def test_population_module_never_names_the_grain_store_field() -> None:
    """§7.3 的反向扫描：人口层里 grep 不到那个粮存量字段。

    存量已在满足系数里被消耗过一次，再扣一次就是双花，而上面那条守恒测试
    根本抳不到——它守的是人，不是粮。所以这里直接扫源码。
    """
    src = Path(population.__file__).read_text(encoding="utf-8")
    assert "food_" + "stock" not in src


# ------------------------------------------------------------------ D-137 看门测试
def test_two_worlds_in_one_turn_get_separate_modifier_stacks() -> None:
    """同一回合内权威世界与决策副本各持一份修正集（D-137）。

    A2 阶段两个 provider 都返回空列表，所以这里比的是**对象身份**而不是内容：
    内容相等正是旧缺陷当下看不出来的原因，A4 设施上线后才会变成真差异。
    """
    _fresh()
    authoritative = _world_on("twin")
    decision_copy = _world_on("twin")  # 同一个 sim id
    first = turn_modifiers(authoritative, 1)
    second = turn_modifiers(decision_copy, 1)
    assert first is not second
    assert turn_modifiers(authoritative, 1) is first  # 同一世界仍全相复用
    assert turn_modifiers(decision_copy, 1) is second
    assert turn_modifiers(authoritative, 2) is not first  # 新回合顶掉旧回合


# ------------------------------------------------------------------ §7.4 战损
def test_war_damage_only_touches_occupied_cells() -> None:
    _fresh()
    _install({"war_loss_per_year": 0.10})
    world = _world_on("war")
    for cell in world.hex_grid.values():
        cell.controller_country_id = cell.owner_country_id
    key = sorted(world.cell_state)[0]
    occupied = world.hex_grid[key]
    intruder = next(c for c in sorted(world.countries) if c != occupied.owner_country_id)
    occupied.controller_country_id = intruder
    before = {k: s.population for k, s in world.cell_state.items()}
    events = apply_war_damage(world, 3)
    after = {k: s.population for k, s in world.cell_state.items()}
    assert after[key] < before[key]
    for other_key in before:
        if other_key != key:
            assert after[other_key] == before[other_key], other_key
    assert _impact(events, population.WAR_LOSS_EVENT_TYPE, "deaths") > 0


def test_war_damage_is_a_noop_without_the_knob() -> None:
    _fresh()
    world = _world_on("warnoop")
    before = {k: s.population for k, s in world.cell_state.items()}
    assert apply_war_damage(world, 3) == []
    assert {k: s.population for k, s in world.cell_state.items()} == before


# ------------------------------------------------------------------ X-A-3 的 A 侧产物
def test_projected_food_need_is_none_until_calibrated() -> None:
    """未标定时返回 ``None`` 而不是 0——恒 0 正是这条旧欠账当年的症状。"""
    _fresh()
    _install({})
    world = _world_on("proj")
    cid = sorted(world.countries)[0]
    assert population.projected_food_need(world, cid) is None

    _fresh()
    _install({"food_per_capita_per_year": 0.5})
    calibrated = _world_on("proj2")
    cid = sorted(calibrated.countries)[0]
    projected = population.projected_food_need(calibrated, cid)
    assert projected is not None and projected > 0.0


def test_a_facility_on_one_world_does_not_leak_into_the_twin() -> None:
    """D-137 的内容比对版：设施上线后，这条才第一次真能看见旧缺陷。

    上面那条看门测试守的是缓存语义，比的是对象身份——A2 阶段两个 provider 都返回
    空表，内容本来就相等。如今权威世界建一座粮仓、决策副本没有：若缓存仍只按
    sim_id 分键，副本就会读到一座在自己视野里并不存在的设施的产出，而两侧断言
    照样全绿。

    规则包必须同时塞进两个入口：``civ._RULESET_CACHE`` 管不到设施修正项的产出，
    provider 侧的 ``_ruleset_of()`` 直读磁盘，而磁盘上的 classical 到 A6 前
    ``modifiers`` 全空（D-143）。导入写在函数内：本文件的模块级导入按 A3 原样不动。
    """
    from app.domain.enums import FacilityKind
    from app.domain.modifiers import ModifierSource
    from app.engine import modifier_providers_world as mpw
    from app.engine.registry_bootstrap import bootstrap_registries

    _fresh()
    bootstrap_registries()
    ruleset = Ruleset.model_validate(
        {
            "ruleset_id": "classical",
            "turn_span_years": 1.0,
            "works_grant_factor_adopted": 1.0,
            "works_grant_factor_partial": 0.5,
            "facilities": {"GRANARY": {"modifiers": {"FOOD_YIELD": {"add": 3.0}}}},
        }
    )
    civ._RULESET_CACHE["classical"] = ruleset
    original = mpw._ruleset_of
    mpw._ruleset_of = lambda _world, _r=ruleset: _r
    try:
        authoritative = _world_on("twin-facility")
        decision_copy = _world_on("twin-facility")  # 同一个 sim id
        key = sorted(authoritative.cell_state)[0]
        authoritative.cell_state[key].facilities.append(FacilityKind.GRANARY)
        mine = turn_modifiers(authoritative, 1)
        theirs = turn_modifiers(decision_copy, 1)
        assert any(
            m.source is ModifierSource.FACILITY and m.scope_id == key for m in mine
        ), "权威世界应当看到自己那座粮仓的修正项"
        assert not any(m.source is ModifierSource.FACILITY for m in theirs), (
            "决策副本没有那座粮仓，一条 FACILITY 修正项都不该看到"
        )
    finally:
        mpw._ruleset_of = original
        reset_registries()
