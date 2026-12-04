"""场景加载与校验（施工文档 3.3.2 / §5 步骤 2）。"""
from app.scenarios.loader import (
    Scenario,
    ScenarioLoadResult,
    ScenarioSchemaError,
    load_scenario,
    load_scenario_dict,
)

# 向后兼容别名（预重置前命名）
LoadResult = ScenarioLoadResult

__all__ = [
    "Scenario",
    "ScenarioLoadResult",
    "ScenarioSchemaError",
    "LoadResult",
    "load_scenario",
    "load_scenario_dict",
]
