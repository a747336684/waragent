"""A1 接线守卫：十个挂钩点真的被编排器调用了，且次序符合 §〇 回合图与 §4.4。

为什么必须有这个文件：接线是 A1 的全部价值，而接线是最容易被静默改坏的东西。
删掉编排器里任意一行钩子调用，另外 952 个测试没有一个会变红——它们测的是钩子
自身的行为（A1 阶段全是空桩，删了也照样返回空列表）。所以这里测的不是钩子做了
什么，而是「编排器有没有叫它」。``turn_orchestrator.py`` 在 A1 之后对双方冻结，
本文件就是那道冻结的看门狗。

为什么用真回合而不是源码字符串匹配：匹配源文本只能证明某个函数名出现在文件里，
证明不了它在运行时真的被调用（可能在一个永假的分支里，也可能在一段死代码里）。
这里的做法是把编排器命名空间里的十二个名字各包一层探针（包的是真函数，转发全部
参数与返回值），跑一个真回合，只记录「谁被叫了、按什么顺序」。行为零改动。

覆盖的两条铁律（改坏任一条都会在这里变红）：
  - §〇 UPKEEP 内部次序：延迟代价 → 采集修正栈 → 人口 → 税收 → 贸易 → 建设 → 朝廷钩子
  - §4.4：所有国家的 ``apply_civ_allocation`` 必须早于**任何**一次 ``maybe_run_policy_shift``
"""
from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.domain.modifiers import (
    Modifier,
    ModifierKind,
    ModifierScope,
    ModifierSource,
    register_provider,
    reset_registries,
    turn_modifiers,
)
from app.engine import turn_orchestrator as orch_mod
from app.engine.turn_orchestrator import TurnOrchestrator
from app.persistence.database import Database
from app.scenarios.loader import load_scenario, load_scenario_dict

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios",
    "default_world.yaml",
)

# 编排器命名空间里被接线的十二个名字。前两个不是 §〇 的挂钩点，但它们的相对位置
# 本身就是契约：A0 的延迟代价必须最先兑现，bootstrap 必须紧贴采集之前。
_UPKEEP_ORDER = (
    "apply_deferred_domestic_effects",
    "bootstrap_registries",
    "initialize_court_civ_state",
    "turn_modifiers",
    "apply_population_turn",
    "apply_cell_taxation",
    "apply_trade_turn",
    "advance_construction",
    "preview_court_upkeep_hook",
)
# 这两个按国调用（签名收单个 ExecutionContext），所以次数等于国家数而不是 1。
_PER_COUNTRY = ("apply_civ_allocation", "maybe_run_policy_shift")
_AFTERMATH = ("apply_war_damage", "run_court_aftermath_hook")
# 决策副本（``world_for_decisions``）会把 UPKEEP 的一部分前置步骤跑第二遍，好让大臣
# 看到「结算之后」的世界（§3.2 / G1）。所以这一类名字一回合出现两次，不是漏洞。
_MIRRORED_ON_DECISION_COPY = tuple(
    name for name in _UPKEEP_ORDER if name != "preview_court_upkeep_hook"
)
_ONCE_PER_TURN = (
    ("preview_court_upkeep_hook", "run_court_upkeep_hook")
    + _AFTERMATH
)
_ALL_NAMES = _UPKEEP_ORDER + ("run_court_upkeep_hook",) + _PER_COUNTRY + _AFTERMATH


# ---------------------------------------------------------------- 夹具
def _court_off_scenario():
    """与 test_turn_orchestrator.py 同一配方：关掉朝廷开关走香草引擎路径。

    A1 的十个钩子在 ``court_enabled`` 两种取值下都必须被调用，本文件取关闭这一路，
    因为它最短、最快，且能证明「朝廷关掉时 B 的空桩照样被叫到」。
    """
    raw = load_scenario(SCENARIO_PATH).scenario.model_dump(mode="json")
    raw["court_enabled"] = False
    raw.pop("courts", None)
    raw.pop("court_constants", None)
    return load_scenario_dict(raw)


def _bootstrap():
    lr = _court_off_scenario()
    tmp = tempfile.NamedTemporaryFile(
        prefix="waragent_wiring_", suffix=".sqlite", delete=False
    )
    tmp.close()
    db = Database(tmp.name)
    orch = TurnOrchestrator(db)
    sim = orch.bootstrap(lr.scenario, random_seed=42, max_turns=10)
    return orch, db, sim, len(lr.scenario.countries)


@contextmanager
def _spy_all():
    """把十二个名字各包一层探针，退出时无条件还原。

    不用 monkeypatch 而是自己包：还原写在 ``finally`` 里，断言中途失败也不会把
    探针漏给后面的测试文件（这个跑测器是单进程顺序执行的，漏出去会污染全局）。
    """
    log: list[str] = []
    originals: dict[str, object] = {}

    def make(name, orig):
        def wrapper(*args, **kwargs):
            log.append(name)
            return orig(*args, **kwargs)

        return wrapper

    for name in _ALL_NAMES:
        orig = getattr(orch_mod, name)
        originals[name] = orig
        setattr(orch_mod, name, make(name, orig))
    try:
        yield log
    finally:
        for name, orig in originals.items():
            setattr(orch_mod, name, orig)


def _first(log: list[str], name: str) -> int:
    assert name in log, f"{name} 从未被调用"
    return log.index(name)


def _last(log: list[str], name: str) -> int:
    assert name in log, f"{name} 从未被调用"
    return len(log) - 1 - log[::-1].index(name)


# ---------------------------------------------------------------- 调用次数
def test_every_hook_is_called_exactly_once_per_turn():
    orch, db, sim, n_countries = _bootstrap()
    try:
        with _spy_all() as log:
            result = orch.advance(sim.id, expected_turn=0, idempotency_key="wire-1")
        for name in _ALL_NAMES:
            assert name in log, f"{name} 从未被调用：A1 的接线断了"
        for name in _ONCE_PER_TURN:
            assert log.count(name) == 1, f"{name} 一回合应当只调用一次，实际 {log.count(name)}"
        for name in _MIRRORED_ON_DECISION_COPY:
            assert log.count(name) == 2, (
                f"{name} 应当跑两遍（决策副本 + 权威世界，§3.2/G1），实际 {log.count(name)}"
            )
        for name in _PER_COUNTRY:
            assert log.count(name) == n_countries, (
                f"{name} 按国调用，应当等于国家数 {n_countries}，实际 {log.count(name)}"
            )
        # 采集修正栈的观测键：ruleset_id == "" 时必须是 0（§4.3 的 feature flag）。
        assert result.phase_results["CIV_MODIFIERS"] == 0
        # 新增观测键不得干扰既有相位计数。
        assert result.phase_results["UPKEEP"] > 0
    finally:
        db.close()


def test_hooks_fire_again_on_the_next_turn():
    """一回合一次，而不是一进程一次。

    ``bootstrap_registries`` 是幂等的，很容易被人「优化」成只在开局调一次；
    那样一来热重启或换 simulation 之后修正栈就会静默变空。
    """
    orch, db, sim, n_countries = _bootstrap()
    try:
        with _spy_all() as log:
            orch.advance(sim.id, expected_turn=0, idempotency_key="wire-a")
            orch.advance(sim.id, expected_turn=1, idempotency_key="wire-b")
        for name in _ONCE_PER_TURN:
            assert log.count(name) == 2, f"{name} 两回合应当调用两次，实际 {log.count(name)}"
        for name in _MIRRORED_ON_DECISION_COPY:
            assert log.count(name) == 4
        for name in _PER_COUNTRY:
            assert log.count(name) == 2 * n_countries
    finally:
        db.close()


def test_idempotent_replay_does_not_re_run_hooks():
    """重复 advance 命中幂等缓存，不得二次结算（施工文档 3.3.2）。

    钩子被重放会让拨付、税收、战损各算两遍——这是本步最贵的一类错。
    """
    orch, db, sim, _ = _bootstrap()
    try:
        orch.advance(sim.id, expected_turn=0, idempotency_key="same-key")
        with _spy_all() as log:
            orch.advance(sim.id, expected_turn=0, idempotency_key="same-key")
        assert log == [], f"幂等重放不应触发任何钩子，实际触发了 {sorted(set(log))}"
    finally:
        db.close()


def test_complete_civ_upkeep_is_mirrored_onto_the_decision_copy():
    """D-220：决策副本与权威世界各跑一次完整文明 UPKEEP。"""
    orch, db, sim, _ = _bootstrap()
    try:
        with _spy_all() as log:
            orch.advance(sim.id, expected_turn=0, idempotency_key="wire-mirror")
        for name in _MIRRORED_ON_DECISION_COPY:
            assert log.count(name) == 2, name
        assert log.count("preview_court_upkeep_hook") == 1
        assert log.count("run_court_upkeep_hook") == 1
    finally:
        db.close()


# ---------------------------------------------------------------- 调用次序
def test_upkeep_hook_order_follows_the_turn_map():
    """§〇 UPKEEP：⓪ 延迟代价 → ① 采集 → ② 人口 → ③ 税收 → ④ 贸易 → ⑤ 建设 → ⑥ 朝廷。"""
    orch, db, sim, _ = _bootstrap()
    try:
        with _spy_all() as log:
            orch.advance(sim.id, expected_turn=0, idempotency_key="wire-order")
        positions = [_first(log, name) for name in _UPKEEP_ORDER]
        assert positions == sorted(positions), (
            "UPKEEP 次序被改动了；期望次序 "
            + " -> ".join(_UPKEEP_ORDER)
            + f"，实际下标 {positions}"
        )
        authoritative = _MIRRORED_ON_DECISION_COPY + ("run_court_upkeep_hook",)
        auth_positions = [_last(log, name) for name in authoritative]
        assert auth_positions == sorted(auth_positions)
    finally:
        db.close()


def test_bootstrap_and_state_initialization_precede_collection():
    """``bootstrap_registries()`` 必须紧贴采集之前——中间插任何东西都不安全。

    采集只认已登记的 provider：登记晚一步，``collect_modifiers`` 会**静默**返回空
    修正集而不是报错。这一条是「相邻」而不只是「更早」，所以断言下标恰好差 1。
    """
    orch, db, sim, _ = _bootstrap()
    try:
        with _spy_all() as log:
            orch.advance(sim.id, expected_turn=0, idempotency_key="wire-adj")
        bootstrap_i = _first(log, "bootstrap_registries")
        initialize_i = _first(log, "initialize_court_civ_state")
        collect_i = _first(log, "turn_modifiers")
        assert initialize_i == bootstrap_i + 1
        assert collect_i == initialize_i + 1
    finally:
        db.close()


def test_all_allocations_precede_every_policy_shift():
    """§4.4 铁律，且是「全部早于全部」而不是「同国内部早于」。

    拨付读本回合的君主裁断，国策改弦改变下一回合的修正栈。若把两者合进一个
    按国循环，甲国的国策改弦就会排在乙国的拨付之前——乙国的拨付于是提前吃到了
    下回合的国策。这个错在单国场景下永远测不出来，只有多国才暴露。
    """
    orch, db, sim, n_countries = _bootstrap()
    try:
        assert n_countries > 1, "这条铁律只有多国场景才测得出来"
        with _spy_all() as log:
            orch.advance(sim.id, expected_turn=0, idempotency_key="wire-444")
        assert _last(log, "apply_civ_allocation") < _first(log, "maybe_run_policy_shift")
    finally:
        db.close()


def test_decision_hooks_sit_between_upkeep_and_aftermath():
    """相位次序：UPKEEP ⑥ < 拨付 < 战损 < 朝廷战后钩子。"""
    orch, db, sim, _ = _bootstrap()
    try:
        with _spy_all() as log:
            orch.advance(sim.id, expected_turn=0, idempotency_key="wire-phase")
        assert _last(log, "run_court_upkeep_hook") < _first(log, "apply_civ_allocation")
        assert _last(log, "maybe_run_policy_shift") < _first(log, "apply_war_damage")
        assert _first(log, "apply_war_damage") < _first(log, "run_court_aftermath_hook")
    finally:
        db.close()


# ---------------------------------------------------------------- 按回合缓存
@pytest.fixture(autouse=True)
def _clean_registries():
    """每个用例前后都清空登记表与按回合缓存。

    缓存是模块级状态：一个用例留下的修正集会让下一个用例静默命中，那种红非常难查。
    """
    reset_registries()
    yield
    reset_registries()


def _fake_world(ruleset_id="classical", sim_id="sim-1"):
    return SimpleNamespace(
        ruleset_id=ruleset_id, simulation=SimpleNamespace(id=sim_id)
    )


def _counting_provider():
    calls: list[int] = []

    def provider(world):
        calls.append(1)
        return [
            Modifier(
                kind=ModifierKind.FOOD_YIELD,
                source=ModifierSource.ERA,
                source_id="probe",
                scope=ModifierScope.WORLD,
                add=1.0,
            )
        ]

    return provider, calls


def test_turn_modifiers_collects_once_per_turn():
    provider, calls = _counting_provider()
    register_provider(ModifierSource.ERA, provider)
    world = _fake_world()
    first = turn_modifiers(world, 3)
    second = turn_modifiers(world, 3)
    assert len(calls) == 1, "同一回合内重复采集违背 §〇 UPKEEP ① 的「一回合一次」"
    assert second is first, "同一回合两次取用必须是同一份对象，否则会出现两份修正集"


def test_turn_modifiers_recollects_on_a_new_turn():
    provider, calls = _counting_provider()
    register_provider(ModifierSource.ERA, provider)
    world = _fake_world()
    turn_modifiers(world, 3)
    turn_modifiers(world, 4)
    assert len(calls) == 2, "新回合必须重采：修正栈会随设施完工与国策改弦变化"


def test_turn_modifiers_keeps_only_one_turn_per_simulation():
    """缓存不随回合数增长：新回合顶掉旧回合，回头取旧回合会重采。"""
    provider, calls = _counting_provider()
    register_provider(ModifierSource.ERA, provider)
    world = _fake_world()
    turn_modifiers(world, 3)
    turn_modifiers(world, 4)
    turn_modifiers(world, 3)
    assert len(calls) == 3


def test_turn_modifiers_is_isolated_between_simulations():
    provider, calls = _counting_provider()
    register_provider(ModifierSource.ERA, provider)
    turn_modifiers(_fake_world(sim_id="sim-A"), 1)
    turn_modifiers(_fake_world(sim_id="sim-B"), 1)
    assert len(calls) == 2, "两个模拟共用一份缓存会让它们互相污染修正栈"


def test_turn_modifiers_returns_empty_when_ruleset_is_off():
    """§4.3：``ruleset_id == ""`` 时一个 provider 都不该被叫到。"""
    provider, calls = _counting_provider()
    register_provider(ModifierSource.ERA, provider)
    assert turn_modifiers(_fake_world(ruleset_id=""), 1) == []
    assert calls == []


def test_reset_registries_clears_the_turn_cache():
    """夹具清表必须连缓存一起清，否则上一个用例的修正集会静默漏进下一个。"""
    provider, calls = _counting_provider()
    register_provider(ModifierSource.ERA, provider)
    world = _fake_world()
    turn_modifiers(world, 7)
    reset_registries()
    register_provider(ModifierSource.ERA, provider)
    turn_modifiers(world, 7)
    assert len(calls) == 2


def test_turn_modifiers_tolerates_a_world_without_simulation():
    """钩子可以脱离编排器单测，此时 ``world`` 常是个不带 simulation 的假对象。

    这里不能抛异常：抛了就等于强迫 A2 至 A5 的单测都去造一个完整 Simulation。
    """
    provider, calls = _counting_provider()
    register_provider(ModifierSource.ERA, provider)
    bare = SimpleNamespace(ruleset_id="classical")
    assert len(turn_modifiers(bare, 1)) == 1
    assert len(calls) == 1
