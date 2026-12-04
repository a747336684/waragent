"""A1 契约测试：可见性登记表、修正栈口径、注册表幂等、两层钩子空桩。

冻结契约 §2.1–§2.5、§4.5；施工文档 A §12 的硬指标。

本文件一律用 SimpleNamespace 假世界：这里的断言全是**契约形状**的断言，
不需要真 WorldState，也不该因为 WorldState 将来加字段而变红。
"""
from __future__ import annotations

import itertools
from types import SimpleNamespace

import pytest

from app.domain import modifiers as M
from app.domain.court import COURT_SEAT_ORDER, CourtSeat
from app.domain.modifiers import (
    UNWIRED_KINDS,
    Modifier,
    ModifierKind,
    ModifierScope,
    ModifierSource,
    resolve,
)
from app.domain.visibility import CIV_VISIBILITY, all_registered, visible_to
from app.engine import civ_court_hooks as CH
from app.engine import civ_world_hooks as WH
from app.engine import modifier_providers_court as MPC
from app.engine import modifier_providers_world as MPW
from app.engine.registry_bootstrap import bootstrap_registries, reset_registries

# 世界层五个容器（§4.2）。朝廷层的三个不在此列，它们属 COURT_VISIBILITY。
WORLD_CONTAINERS = {
    "cell_state",
    "works_queue",
    "trade_routes",
    "blockades",
    "civ_allocation",
}
# ScoreFacts 不是 WorldState 容器，但仍走同一张可见性表（D-136）。
PRESENTATION_CONTAINERS = {"score_facts"}
COURT_CONTAINERS = {"country_tech", "country_policy", "relation_ledger"}


@pytest.fixture(autouse=True)
def _clean_registries():
    """每个用例前后都清空重建。

    注册表是模块级全局：不隔离，用例之间就会互相污染，而且污染的方向取决于
    收集顺序——那种红会非常难查。
    """
    reset_registries()
    bootstrap_registries()
    yield
    reset_registries()


def _world(ruleset_id: str = ""):
    return SimpleNamespace(ruleset_id=ruleset_id, hex_grid={}, cell_state={})


def _mod(kind, source, source_id, scope, scope_id="", add=0.0, mul=1.0):
    return Modifier(
        kind=kind,
        source=source,
        source_id=source_id,
        scope=scope,
        scope_id=scope_id,
        add=add,
        mul=mul,
    )


# ------------------------------------------------------------------ 注册表幂等
def test_bootstrap_is_idempotent_across_three_calls():
    """文档 A §12 硬指标：连调三次，PROVIDERS 仍恰好六个 source。"""
    for _ in range(3):
        bootstrap_registries()
    assert len(M.PROVIDERS) == 6
    assert set(M.PROVIDERS) == set(ModifierSource)
    # 解锁门只许登记一次。register_facility_gate 是无脑 append，幂等只能靠
    # bootstrap 自己查表——本断言就是在查它有没有真去查。
    assert len(M._FACILITY_GATES) == 1


def test_reset_then_bootstrap_rebuilds_from_the_real_table():
    """reset 之后重建必须仍是 6 + 1，证明幂等判断读的是真实表而非本地记忆。"""
    reset_registries()
    assert len(M.PROVIDERS) == 0
    assert len(M._FACILITY_GATES) == 0
    bootstrap_registries()
    assert len(M.PROVIDERS) == 6
    assert len(M._FACILITY_GATES) == 1


def test_reset_registries_is_the_very_same_function():
    # §2.5 同住：重导出的必须是同一个对象，不是第二份实现。
    assert reset_registries is M.reset_registries


def test_duplicate_provider_registration_is_refused():
    # 静默覆盖会让一整类修正项凭空消失，而两侧测试都会是绿的。
    with pytest.raises(ValueError, match="already registered"):
        M.register_provider(ModifierSource.TERRAIN, lambda w: [])


def test_unwired_kinds_are_exactly_the_two():
    # §2.4：这两个 kind 本步只许在 clamp 表里占位，不得接线。
    assert set(UNWIRED_KINDS) == {
        ModifierKind.STABILITY_DRIFT,
        ModifierKind.DIPLOMATIC_ACCEPTANCE,
    }


# ------------------------------------------------------------------ 修正栈口径
def test_add_applies_before_mul():
    """§2.2.1 公式恒为 (base + Σadd) × Πmul。

    这条断言故意选了能区分两种次序的数：先加后乘 = 18，先乘后加 = 17。
    """
    mods = [
        _mod(ModifierKind.FOOD_YIELD, ModifierSource.TERRAIN, "plains",
             ModifierScope.CELL, "1,2", add=2.0),
        _mod(ModifierKind.FOOD_YIELD, ModifierSource.FACILITY, "granary",
             ModifierScope.CELL, "1,2", mul=1.5),
    ]
    rv = resolve(10.0, ModifierKind.FOOD_YIELD, [(ModifierScope.CELL, "1,2")], mods)
    assert rv.value == 18.0
    assert rv.base == 10.0
    assert rv.clamped is False
    # applied 就是参与本次结算的全部修正项，禁止事后反推。
    assert len(rv.applied) == 2


def test_all_four_scopes_aggregate_in_one_pass():
    """§2.2.2：四层的 add 与 mul 全部参与同一次聚合，不分层结算。

    分层结算会得到 ((((1+1)*2)+1)*2) = 10；一次聚合得到 (1+1+1)*(2*2) = 12。
    """
    mods = [
        _mod(ModifierKind.TAX_RATE, ModifierSource.ERA, "era",
             ModifierScope.WORLD, "", add=1.0, mul=2.0),
        _mod(ModifierKind.TAX_RATE, ModifierSource.POLICY, "pol",
             ModifierScope.COUNTRY, "A", add=1.0, mul=2.0),
    ]
    chain = [(ModifierScope.WORLD, ""), (ModifierScope.COUNTRY, "A")]
    rv = resolve(1.0, ModifierKind.TAX_RATE, chain, mods)
    assert rv.value == 12.0


def test_scope_chain_order_never_changes_the_result():
    """§2.2.3：内部按 SCOPE_ORDER 重排，不信任调用方给的顺序。

    二十四种排列全部**逐位相等**（==，不是 approx）：一旦哪天改成按调用方顺序
    聚合，浮点末位就会随排列漂动，而那种不确定性在回放里是灾难。
    """
    mods = [
        _mod(ModifierKind.GOLD_YIELD, ModifierSource.ERA, "e",
             ModifierScope.WORLD, "", add=0.1, mul=1.1),
        _mod(ModifierKind.GOLD_YIELD, ModifierSource.POLICY, "p",
             ModifierScope.COUNTRY, "A", add=0.2, mul=1.2),
        _mod(ModifierKind.GOLD_YIELD, ModifierSource.TECH, "t",
             ModifierScope.REGION, "R1", add=0.3, mul=1.3),
        _mod(ModifierKind.GOLD_YIELD, ModifierSource.TERRAIN, "h",
             ModifierScope.CELL, "1,2", add=0.4, mul=1.4),
    ]
    chain = [
        (ModifierScope.WORLD, ""),
        (ModifierScope.COUNTRY, "A"),
        (ModifierScope.REGION, "R1"),
        (ModifierScope.CELL, "1,2"),
    ]
    expected = resolve(1.0, ModifierKind.GOLD_YIELD, chain, mods)
    expected_ids = [m.source_id for m in expected.applied]
    assert expected_ids == ["e", "p", "t", "h"]  # SCOPE_ORDER 的次序
    for perm in itertools.permutations(chain):
        rv = resolve(1.0, ModifierKind.GOLD_YIELD, list(perm), mods)
        assert rv.value == expected.value
        assert [m.source_id for m in rv.applied] == expected_ids


def test_same_scope_sorts_by_source_then_source_id():
    """§2.2.3：同 kind 同 scope 的多条按 (source, source_id) 字典序稳定排序。"""
    mods = [
        _mod(ModifierKind.FOOD_YIELD, ModifierSource.TERRAIN, "b",
             ModifierScope.CELL, "1,2"),
        _mod(ModifierKind.FOOD_YIELD, ModifierSource.FACILITY, "z",
             ModifierScope.CELL, "1,2"),
        _mod(ModifierKind.FOOD_YIELD, ModifierSource.TERRAIN, "a",
             ModifierScope.CELL, "1,2"),
    ]
    rv = resolve(1.0, ModifierKind.FOOD_YIELD, [(ModifierScope.CELL, "1,2")], mods)
    got = [(m.source.value, m.source_id) for m in rv.applied]
    assert got == sorted(got)


def test_only_matching_kind_and_scope_id_participate():
    """别的 kind、别的 scope_id 都不得混进来——串号会让产出凭空多一截。"""
    mods = [
        _mod(ModifierKind.FOOD_YIELD, ModifierSource.TERRAIN, "mine",
             ModifierScope.CELL, "1,2", add=5.0),
        _mod(ModifierKind.GOLD_YIELD, ModifierSource.TERRAIN, "other_kind",
             ModifierScope.CELL, "1,2", add=100.0),
        _mod(ModifierKind.FOOD_YIELD, ModifierSource.TERRAIN, "other_cell",
             ModifierScope.CELL, "9,9", add=100.0),
    ]
    rv = resolve(0.0, ModifierKind.FOOD_YIELD, [(ModifierScope.CELL, "1,2")], mods)
    assert rv.value == 5.0
    assert [m.source_id for m in rv.applied] == ["mine"]


def test_clamp_marks_clamped_and_payload_reports_the_pre_clamp_value():
    """§2.2.4：夹取一旦发生就产事件、不静默；载荷要同时给出夹前与夹后。

    resolve 只认 clamp_for 这一个协议，所以这里用个假规则包即可——本用例
    要验的是夹取口径，不是 YAML 加载。
    """
    mods = [
        _mod(ModifierKind.FOOD_YIELD, ModifierSource.TERRAIN, "x",
             ModifierScope.WORLD, "", add=100.0),
    ]
    fake_ruleset = SimpleNamespace(clamp_for=lambda kind: (0.0, 5.0))
    rv = resolve(
        1.0,
        ModifierKind.FOOD_YIELD,
        [(ModifierScope.WORLD, "")],
        mods,
        fake_ruleset,
    )
    assert rv.clamped is True
    assert rv.value == 5.0
    payload = rv.clamp_payload()
    assert payload["clamped_value"] == 5.0
    # 夹前值 101 必须还在，否则没人知道夹掉了多少。
    assert payload["raw_value"] == 101.0
    assert payload["base"] == 1.0
    assert payload["kind"] == ModifierKind.FOOD_YIELD.value
    assert payload["source_ids"] == [f"{ModifierSource.TERRAIN.value}:x"]


def test_clamp_payload_raw_value_is_bit_identical_to_resolve():
    """D-124：raw_value 是现算的，必须与 resolve 内部的 raw **逐位**相等。

    取一串故意不好约的浮点：只要 clamp_payload 的累加/累乘次序与 resolve 不一致，
    末位就会差，这条断言就会红。不夹取时 value 就是 raw，因此可以直接对比。
    """
    mods = [
        _mod(ModifierKind.RESEARCH_RATE, ModifierSource.ERA, "a",
             ModifierScope.WORLD, "", add=0.1, mul=1.1),
        _mod(ModifierKind.RESEARCH_RATE, ModifierSource.TECH, "b",
             ModifierScope.WORLD, "", add=0.2, mul=1.3),
        _mod(ModifierKind.RESEARCH_RATE, ModifierSource.POLICY, "c",
             ModifierScope.WORLD, "", add=0.7, mul=0.9),
    ]
    rv = resolve(0.3, ModifierKind.RESEARCH_RATE, [(ModifierScope.WORLD, "")], mods)
    assert rv.clamped is False
    assert rv.clamp_payload()["raw_value"] == rv.value


def test_resolve_without_ruleset_never_clamps():
    mods = [
        _mod(ModifierKind.FOOD_YIELD, ModifierSource.TERRAIN, "x",
             ModifierScope.WORLD, "", add=1e9),
    ]
    rv = resolve(0.0, ModifierKind.FOOD_YIELD, [(ModifierScope.WORLD, "")], mods)
    assert rv.clamped is False
    assert rv.value == 1e9


def test_modifier_is_frozen():
    # 冻结模型：修正项一旦造出就不许改，否则「为什么是这个数」无法回答。
    m = _mod(ModifierKind.FOOD_YIELD, ModifierSource.TERRAIN, "x", ModifierScope.WORLD)
    with pytest.raises(Exception):
        m.add = 5.0


# ------------------------------------------------------------------ 可见性登记表
def test_world_visibility_has_thirty_seven_fields():
    assert len(CIV_VISIBILITY) == 37


def test_world_visibility_covers_exactly_the_five_containers():
    assert {k.split(".")[0] for k in CIV_VISIBILITY} == (
        WORLD_CONTAINERS | PRESENTATION_CONTAINERS
    )


def test_court_containers_never_leak_into_the_world_table():
    # §2.3 层间边界：这三个容器归 B 的 COURT_VISIBILITY，A 的表里一个都不许有。
    for path in CIV_VISIBILITY:
        assert path.split(".")[0] not in COURT_CONTAINERS


def test_derived_progress_is_not_registered_but_its_parts_are():
    # D-123：progress 是派生属性，不存储、不登记；两个分量各自登记。
    assert "works_queue.progress" not in CIV_VISIBILITY
    assert "works_queue.industry_invested" in CIV_VISIBILITY
    assert "works_queue.industry_required" in CIV_VISIBILITY


def test_every_field_path_is_container_dot_field():
    # §4.5：路径形状固定，且**不含 dict 键**——一条登记覆盖该容器全部实例。
    for path in CIV_VISIBILITY:
        assert path.count(".") == 1
        container, field = path.split(".")
        assert container and field


def test_each_world_field_appears_exactly_once_in_the_union():
    union = all_registered()
    for path, seats in CIV_VISIBILITY.items():
        assert path in union
        assert union[path] == seats


def test_unregistered_field_is_invisible_rather_than_an_error():
    """§4.5 默认拒：未登记 → False，不抛异常也不放行。

    抛异常会让一个新字段把整局搞崩，放行则让情报体系静默漏水。
    """
    for seat in COURT_SEAT_ORDER:
        assert visible_to("cell_state.no_such_field", seat) is False
        assert visible_to("totally_bogus.field", seat) is False


def test_monarch_sees_every_world_field():
    # 君主要在四奏报之上做裁断，看不全就没法裁。
    for path in CIV_VISIBILITY:
        assert visible_to(path, CourtSeat.MONARCH) is True


def test_every_field_is_visible_to_at_least_one_seat():
    # 一个谁都看不见的字段等于没接线，只会让提示词静默少一行。
    for path, seats in CIV_VISIBILITY.items():
        assert len(seats) >= 1


# ------------------------------------------------------- §4.3 总开关与两层空桩
def test_world_providers_are_silent_when_ruleset_id_is_blank():
    w = _world("")
    assert MPW.terrain_provider(w) == []
    assert MPW.facility_provider(w) == []
    assert M.collect_modifiers(w) == []


def test_world_facility_gate_always_allows():
    # 世界层不设科技门；A 拿到 False 只记 GATE_LOCKED，不问原因。
    assert MPW.world_facility_gate(_world(), "A", None) is True


def test_court_providers_are_the_four_court_sources_and_all_empty():
    assert set(MPC.COURT_PROVIDERS) == {
        ModifierSource.ERA,
        ModifierSource.TECH,
        ModifierSource.POLICY,
        ModifierSource.LEGACY,
    }
    w = _world()
    assert all(fn(w) == [] for fn in MPC.COURT_PROVIDERS.values())


def test_court_hooks_are_silent_stubs():
    w = _world()
    assert CH.run_court_upkeep_hook(w, 1) is None
    assert CH.maybe_run_policy_shift(w, None) is None
    assert CH.run_court_aftermath_hook(w, 1) is None


def test_world_hooks_return_empty_event_lists():
    w = _world()
    assert WH.apply_population_turn(w, 1) == []
    assert WH.apply_cell_taxation(w, 1) == []
    assert WH.apply_trade_turn(w, 1) == []
    assert WH.advance_construction(w, 1) == []
    assert WH.apply_war_damage(w, 1) == []


def test_apply_civ_allocation_keeps_both_frozen_call_forms():
    # 冻结的两参形式与 seq_start 关键字都必须成立：B 的调用点按前者写的。
    w = _world()
    assert WH.apply_civ_allocation(w, None) == []
    assert WH.apply_civ_allocation(w, None, seq_start=7) == []


def test_b_side_stubs_are_importable():
    """B1–B4 未到时 A 的代码必须已经能 import 这四个空桩，否则两侧无法并行。"""
    from app.domain import visibility_court
    from app.domain.legacy_policy import CountryPolicyState
    from app.domain.relations_ledger import RelationLedger
    from app.domain.tech import CountryTechState

    assert CountryTechState is not None
    assert CountryPolicyState is not None
    assert RelationLedger is not None
    assert visibility_court is not None
