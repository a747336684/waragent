"""场景加载器测试（施工步骤 2）。

覆盖：
- 合法路径：默认场景加载通过（国家、地区、条约数量与预期一致）。
- 非法场景（施工步骤 2 列举的 6 类，每类至少一条失败用例）：
    1. 重复 ID（region）
    2. 邻接非双向对称
    3. 断裂地图（不连通）
    4. 非法初始条约（PEACE / 不存在参与方）
    5. 首都归属错误（不存在 / owner 非本国）
    6. geometry 顶点数 < 3
失败用例均验证 :class:`ScenarioSchemaError` 消息含预期关键字。
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from app.scenarios.loader import Scenario, ScenarioSchemaError, load_scenario, load_scenario_text

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_YAML_PATH = REPO_ROOT / "scenarios" / "default_world.yaml"


@pytest.fixture(scope="module")
def default_raw() -> dict:
    return yaml.safe_load(DEFAULT_YAML_PATH.read_text(encoding="utf-8"))


# ------------------------------------------------------------------ Happy path
def test_default_world_loads_and_matches_11_13_shape() -> None:
    """施工文档 11.13：8 国 × 24 地区、1 ALLIANCE / 2 NON_AGGRESSION / 2 TRADE，无初始战争。"""
    result = load_scenario(DEFAULT_YAML_PATH)
    scn: Scenario = result.scenario
    assert scn.scenario_id == "default_world"
    assert len(scn.countries) == 8
    assert len(scn.regions) == 24
    types = [t.type.value for t in scn.treaties]
    assert sum(1 for x in types if x == "ALLIANCE") == 1
    assert sum(1 for x in types if x == "NON_AGGRESSION") == 2
    assert sum(1 for x in types if x == "TRADE") == 2
    # 首都初始工事 == 1，非首都 == 0
    capitals = {c.capital_region_id for c in scn.countries}
    for r in scn.regions:
        if r.id in capitals:
            assert r.fortification_level in (0, 1)
        else:
            assert r.fortification_level == 0
    # controller 已回填
    for r in scn.regions:
        assert r.controller_country_id == r.owner_country_id
    # persona 多样性（施工文档 11.13）
    aggr_high = [c for c in scn.countries if c.persona.aggression >= 0.7]
    honor_high = [c for c in scn.countries if c.persona.honor_commitments >= 0.75]
    isolationists = [c for c in scn.countries if c.persona.diplomatic_style == "isolationist"]
    assert len(aggr_high) >= 2
    assert len(honor_high) >= 2
    assert len(isolationists) >= 1


def test_default_world_adjacency_is_symmetric() -> None:
    """双向对称硬约束（施工文档 3.1.4）。"""
    result = load_scenario(DEFAULT_YAML_PATH)
    by_id = {r.id: r for r in result.scenario.regions}
    for r in result.scenario.regions:
        for nb in r.neighbors:
            assert nb in by_id, f"unknown neighbor {nb} on {r.id}"
            assert r.id in by_id[nb].neighbors, f"{r.id}->{nb} not mirrored"


def test_default_world_map_is_connected_and_covers_24_regions() -> None:
    from collections import deque

    result = load_scenario(DEFAULT_YAML_PATH)
    by_id = {r.id: r for r in result.scenario.regions}
    start = result.scenario.regions[0].id
    seen = {start}
    q = deque([start])
    while q:
        n = q.popleft()
        for nb in by_id[n].neighbors:
            if nb not in seen:
                seen.add(nb)
                q.append(nb)
    assert len(seen) == 24


# ------------------------------------------------------------------ Illegal cases
def _load(raw: dict) -> Scenario:
    return load_scenario_text(yaml.safe_dump(raw, allow_unicode=True)).scenario


def test_illegal_duplicate_region_id(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    # 追加一份 region[0] 的副本，以产生受控重复 ID（不引入自环干扰）
    raw["regions"].append(copy.deepcopy(raw["regions"][0]))
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    assert any("duplicate region id" in e for e in exc.value.errors)


def test_illegal_asymmetric_adjacency(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    # 删除 ast_2 中的 ast_1，使 ast_1<->ast_2 不对称
    for r in raw["regions"]:
        if r["id"] == "ast_2":
            r["neighbors"] = [n for n in r["neighbors"] if n != "ast_1"]
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    assert any("not symmetric" in e for e in exc.value.errors)


def test_illegal_disconnected_map(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    # 删除 hal_* 与其它国家的全部跨境邻接，并删除反向引用，使 Halcyon 孤立
    halcyon_regions = {"hal_cap", "hal_1", "hal_2"}
    for r in raw["regions"]:
        if r["id"] in halcyon_regions:
            r["neighbors"] = [n for n in r["neighbors"] if n in halcyon_regions]
        else:
            r["neighbors"] = [n for n in r["neighbors"] if n not in halcyon_regions]
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    assert any("map is not connected" in e for e in exc.value.errors)


def test_illegal_initial_peace_treaty(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    raw["treaties"].append(dict(id="peace_junk", type="PEACE",
                                 parties=["asteria", "borealis"], start_turn=0, terms={}))
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    assert any("not allowed as an initial treaty" in e for e in exc.value.errors)


def test_illegal_treaty_party_not_defined(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    raw["treaties"][0]["parties"] = ["asteria", "nonexistent_country"]
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    assert any("is not a defined country" in e for e in exc.value.errors)


def test_illegal_capital_owned_by_other_country(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    # Asteria 的首都改为 Borealis 的首都 ID
    for c in raw["countries"]:
        if c["id"] == "asteria":
            c["capital_region_id"] = "bor_cap"
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    assert any("is owned by" in e and "asteria" in e for e in exc.value.errors)


def test_illegal_capital_missing(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    for c in raw["countries"]:
        if c["id"] == "asteria":
            c["capital_region_id"] = "ghost_region"
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    assert any("does not exist" in e for e in exc.value.errors)


def test_illegal_geometry_below_three_vertices(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    raw["regions"][0]["geometry"] = [[0.0, 0.0], [1.0, 1.0]]
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    # Pydantic model_validator 先拦住，error 字符串应包含 geometry
    assert any("geometry" in e.lower() for e in exc.value.errors)


# ------------------------------------------------------------------ 额外防御性测试
def test_missing_constants_block_is_rejected(default_raw: dict) -> None:
    """施工文档 11.9 / 11.15 硬约束：常量区块不得缺失。"""
    raw = copy.deepcopy(default_raw)
    del raw["economy_constants"]
    with pytest.raises(ScenarioSchemaError):
        _load(raw)


def test_initial_nonzero_war_exhaustion_is_rejected(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    for c in raw["countries"]:
        if c["id"] == "asteria":
            c["war_exhaustion"] = 0.1
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    assert any("war_exhaustion" in e for e in exc.value.errors)


def test_non_capital_with_fortification_is_rejected(default_raw: dict) -> None:
    raw = copy.deepcopy(default_raw)
    for r in raw["regions"]:
        if r["id"] == "ast_2":
            r["fortification_level"] = 1
    with pytest.raises(ScenarioSchemaError) as exc:
        _load(raw)
    assert any("non-capital region" in e for e in exc.value.errors)
