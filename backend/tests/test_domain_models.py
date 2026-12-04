"""领域模型边界测试（施工步骤 2）。

验证契约上的硬约束：数值范围 clamp、枚举取值、Persona 字段、WarGoal 条件必填、
Agreement 参与方不少于 2、Region.geometry 顶点数 ≥ 3、neighbors 不自环。
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.domain.enums import (
    GovernmentStatus,
    MilitaryAction,
    Terrain,
    TreatyType,
    WarGoalType,
)
from app.domain.models import (
    Agreement,
    Country,
    Persona,
    Region,
    Simulation,
    WarGoal,
)


def _persona() -> Persona:
    return Persona(risk_tolerance=0.5, diplomatic_style="pragmatic", aggression=0.4, honor_commitments=0.6)


def _country(**overrides: object) -> Country:
    base: dict[str, object] = dict(
        id="asteria", name="Asteria", color="#4A6FA5",
        treasury=1000, food_stock=500,
        industry=0.6, stability=0.6, diplomatic_reputation=0.6,
        manpower_available=1000, military_quality=0.5, logistics_capacity=1.5,
        capital_region_id="ast_cap",
        persona=_persona(),
        readiness=0.5, morale=0.5,
    )
    base.update(overrides)
    return Country(**base)  # type: ignore[arg-type]


def _region(**overrides: object) -> Region:
    base: dict[str, object] = dict(
        id="ast_cap", name="Cap", owner_country_id="asteria",
        population=10000, food_output=100, industrial_output=50,
        terrain=Terrain.URBAN, infrastructure=0.6, neighbors=[],
        geometry=[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]],
    )
    base.update(overrides)
    return Region(**base)  # type: ignore[arg-type]


def test_country_default_state_is_stable_and_zero_exhaustion() -> None:
    c = _country()
    assert c.government_status is GovernmentStatus.STABLE
    assert c.war_exhaustion == 0.0
    assert c.manpower_mobilized == 0


def test_country_rejects_out_of_range_industry() -> None:
    with pytest.raises(ValidationError):
        _country(industry=1.5)


def test_country_rejects_bad_color() -> None:
    with pytest.raises(ValidationError):
        _country(color="not-a-hex")


def test_country_rejects_negative_treasury() -> None:
    with pytest.raises(ValidationError):
        _country(treasury=-1)


def test_region_rejects_geometry_with_two_vertices() -> None:
    with pytest.raises(ValidationError):
        _region(geometry=[[0.0, 0.0], [1.0, 1.0]])


def test_region_rejects_self_loop_in_neighbors() -> None:
    with pytest.raises(ValidationError):
        _region(neighbors=["ast_cap"])


def test_region_rejects_fortification_level_above_four() -> None:
    with pytest.raises(ValidationError):
        _region(fortification_level=5)


def test_wargoal_take_region_requires_target_region_id() -> None:
    with pytest.raises(ValidationError):
        WarGoal(type=WarGoalType.TAKE_REGION, target_country_id="draken")
    # 以下合法
    g = WarGoal(type=WarGoalType.TAKE_REGION, target_country_id="draken", target_region_id="dra_2")
    assert g.target_region_id == "dra_2"


def test_wargoal_reparations_requires_amount() -> None:
    with pytest.raises(ValidationError):
        WarGoal(type=WarGoalType.REPARATIONS, target_country_id="draken")


def test_agreement_requires_at_least_two_parties() -> None:
    with pytest.raises(ValidationError):
        Agreement(id="t1", type=TreatyType.ALLIANCE, parties=["asteria"], start_turn=0)


def test_simulation_max_turns_clamped_to_limit() -> None:
    """v2.0 第二步：上限从 50 抬到 ``MAX_TURNS_LIMIT``（§6.1）。

    「回合」与「年」解耦后，0.25 年/回合的规则包需要四倍回合数才能演完同样的年数，
    旧的 50 硬上限会直接把这类规则包卡死。**默认值仍是 50**，所以旧场景零行为变化；
    本例只验证边界搬了家。
    """
    # 函数内局部导入：只有本例需要它，不为一个常量去动文件顶部的导入块。
    from app.domain.constants import MAX_TURNS_LIMIT

    # 旧上限的邻居：以前报错，现在合法。
    assert (
        Simulation(
            id="s1", scenario_id="default_world", random_seed=42, max_turns=51
        ).max_turns
        == 51
    )
    # 新边界上恰好可行。
    assert (
        Simulation(
            id="s1",
            scenario_id="default_world",
            random_seed=42,
            max_turns=MAX_TURNS_LIMIT,
        ).max_turns
        == MAX_TURNS_LIMIT
    )
    # 越界一步即报错。
    with pytest.raises(ValidationError):
        Simulation(
            id="s1",
            scenario_id="default_world",
            random_seed=42,
            max_turns=MAX_TURNS_LIMIT + 1,
        )


def test_military_action_enum_covers_eleven_values() -> None:
    # 施工文档 3.1.1 原为 10 个；v2.0 第二步按冻结契约 §4.1 增加 BLOCKADE
    # （自行决断 D-125），使「封锁」成为可裁断的军事行动，共 11 个。
    assert len(list(MilitaryAction)) == 11
    # 计数之外再钉一条：光看个数，把枚举改名或换掉一个也能蒙混过关。
    assert "BLOCKADE" in MilitaryAction.__members__
