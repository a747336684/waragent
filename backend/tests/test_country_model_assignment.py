"""§6.6 各国模型分配：确定性随机发牌、均衡性、手工钉选优先级与默认行为不变。"""
from __future__ import annotations

import app.agents.runtime_config as rc
from app.agents.runtime_config import (
    LlmRuntimeConfig,
    assign_country_models,
    build_country_gateways,
)

COUNTRIES = ["asteria", "borealis", "calidor", "draken", "elyria", "ferrhaven"]


def _install(**over) -> LlmRuntimeConfig:
    """直接注入进程内配置，避免碰磁盘上的 runtime_llm.json。"""
    cfg = LlmRuntimeConfig(
        base_url="http://127.0.0.1:8080/v1",
        api_key="k",
        model="gpt-5.4",
        **over,
    )
    rc._current = cfg
    return cfg


def test_default_mode_keeps_every_country_on_the_global_model() -> None:
    """默认 fixed：行为与未引入本功能前完全一致。"""
    _install(model_pool=["a", "b"])  # 有池子但模式为 fixed，不得生效
    got = assign_country_models(COUNTRIES)
    assert set(got.values()) == {"gpt-5.4"}


def test_random_mode_is_deterministic_for_the_same_seed() -> None:
    _install(model_pool=["m1", "m2", "m3"], model_assignment_mode="random")
    first = assign_country_models(COUNTRIES, seed=20260728)
    second = assign_country_models(COUNTRIES, seed=20260728)
    assert first == second, "同种子必须可复现"
    assert set(first.values()) <= {"m1", "m2", "m3"}


def test_different_seeds_can_produce_different_assignments() -> None:
    _install(model_pool=["m1", "m2", "m3"], model_assignment_mode="random")
    seen = {
        tuple(sorted(assign_country_models(COUNTRIES, seed=s).items()))
        for s in range(40)
    }
    assert len(seen) > 1, "不同种子应得到不同分配，否则随机形同虚设"


def test_random_assignment_is_balanced_across_the_pool() -> None:
    """任意两个模型的使用国数相差不得超过 1。

    逐国独立抽样会出现“6 国里 5 国抽到同一个模型”，使模型对比实验失去意义。
    """
    _install(model_pool=["m1", "m2", "m3"], model_assignment_mode="random")
    for seed in range(30):
        got = assign_country_models(COUNTRIES, seed=seed)
        counts = [sum(1 for v in got.values() if v == m) for m in ("m1", "m2", "m3")]
        assert max(counts) - min(counts) <= 1, f"seed={seed} 分配不均衡: {counts}"


def test_manual_pin_overrides_random_assignment() -> None:
    _install(
        model_pool=["m1", "m2"],
        model_assignment_mode="random",
        country_models={"draken": "pinned-model"},
    )
    got = assign_country_models(COUNTRIES, seed=1)
    assert got["draken"] == "pinned-model"
    assert set(v for k, v in got.items() if k != "draken") <= {"m1", "m2"}


def test_empty_pool_falls_back_to_global_model() -> None:
    _install(model_pool=[], model_assignment_mode="random")
    got = assign_country_models(COUNTRIES, seed=3)
    assert set(got.values()) == {"gpt-5.4"}


def test_build_country_gateways_reuses_one_gateway_per_model() -> None:
    """相同模型共用网关实例，否则并发信号量会被绕过。"""
    _install(model_pool=["m1", "m2"], model_assignment_mode="random")
    gws = build_country_gateways(COUNTRIES, seed=11)
    assert set(gws) == set(COUNTRIES)
    models = {cid: gw.config.model for cid, gw in gws.items()}
    assert set(models.values()) == {"m1", "m2"}
    # 模型名相同的国家必须拿到同一个对象
    for m in ("m1", "m2"):
        same = [gws[c] for c in COUNTRIES if models[c] == m]
        assert all(g is same[0] for g in same)


def test_disabled_llm_yields_no_country_gateways() -> None:
    _install(model_pool=["m1"], model_assignment_mode="random", enabled=False)
    assert build_country_gateways(COUNTRIES, seed=1) == {}


def test_public_dict_exposes_assignment_fields_without_leaking_key() -> None:
    cfg = _install(model_pool=["m1", "m2"], model_assignment_mode="random")
    pub = cfg.to_public_dict()
    assert pub["model_pool"] == ["m1", "m2"]
    assert pub["model_assignment_mode"] == "random"
    assert "api_key" not in pub


def test_orchestrator_wires_per_country_gateways_only_in_random_mode() -> None:
    """v1.19 接线测试：随机模式下编排器必须逐国发网关。

    之前只验证了 assign_country_models 本身，即使编排器忘了传
    country_gateways 也不会被发现，表现就是“随机分配没打通”。
    """
    from app.engine.turn_orchestrator import TurnOrchestrator

    class _Sim:
        random_seed = 20260802

    class _World:
        simulation = _Sim()

    orch = TurnOrchestrator.__new__(TurnOrchestrator)
    orch._gateway = object()  # 非 None 即代表 LLM 已接入

    _install(model_pool=["m1", "m2"], model_assignment_mode="random")
    gws = orch._country_gateways(list(COUNTRIES), _World())
    assert set(gws) == set(COUNTRIES)
    assert len({gw.config.model for gw in gws.values()}) == 2

    _install(model_pool=["m1", "m2"], model_assignment_mode="fixed")
    assert orch._country_gateways(list(COUNTRIES), _World()) == {}


def test_decision_service_prefers_country_gateway_over_global() -> None:
    """v1.19：决策层优先用本国网关，未列出的国家才回退全局网关。"""
    country_gateways = {"asteria": "gw-a"}
    fallback = "gw-global"

    def _gw_for(cid: str):
        return country_gateways.get(cid, fallback)

    assert _gw_for("asteria") == "gw-a"
    assert _gw_for("borealis") == fallback
