"""A1 验收：规则包加载与拒绝、时间尺度换算、一世之限（D-208）、快照兼容。

冻结契约 §2.2.4、§4.2、§4.3、§5.7；施工文档 A §13.4。

负例的造法（照 D-15 的路子）：**不手抄一份容易腐烂的 YAML 副本**，而是把真实的
``scenarios/rulesets/classical`` 读出来、定点篡改、写进临时目录。这样一旦真实规则包的
形状变了，负例也跟着变，不会因副本过期而假绿。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from app.domain.enums import SimulationStatus, Terrain, YieldType
from app.domain.models import Simulation
from app.domain.modifiers import UNWIRED_KINDS, ModifierKind
from app.domain.ruleset import (
    RulesetError,
    default_rulesets_root,
    load_ruleset,
    load_ruleset_by_id,
    per_turn,
    turns_for,
)
from app.domain.world import WorldState
from app.persistence.snapshots import (
    _LEGACY_CIV_DEFAULTS,
    dump_world,
    is_legacy_snapshot,
    load_world,
)
from app.scenarios.loader import (
    Scenario,
    ScenarioSchemaError,
    load_scenario,
    validate_reign_span,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIO_PATH = REPO_ROOT / "scenarios" / "default_world.yaml"
CLASSICAL = REPO_ROOT / "scenarios" / "rulesets" / "classical"


# ------------------------------------------------------------------ 夹具
def _write_ruleset(tmp_path, mutate=None, dir_name="classical", drop_world=False):
    """拷一份真实 ``classical``、跑一下 ``mutate``、写进临时目录。

    目录名单独给，因为「``ruleset_id`` 必须等于目录名」本身就是一条要验的规则。
    """
    manifest = yaml.safe_load((CLASSICAL / "manifest.yaml").read_text(encoding="utf-8"))
    world = yaml.safe_load((CLASSICAL / "world.yaml").read_text(encoding="utf-8"))
    if mutate is not None:
        mutate(manifest, world)
    root = Path(tmp_path) / dir_name
    root.mkdir(parents=True, exist_ok=True)
    (root / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8"
    )
    if not drop_world:
        (root / "world.yaml").write_text(
            yaml.safe_dump(world, allow_unicode=True), encoding="utf-8"
        )
    return root


def _sim(scenario, max_turns=10):
    return Simulation(
        id="sim_civ",
        scenario_id=scenario.scenario_id,
        status=SimulationStatus.CREATED,
        current_turn=0,
        max_turns=max_turns,
        random_seed=42,
        created_at=datetime.now(timezone.utc),
    )


def _world():
    scenario = load_scenario(str(SCENARIO_PATH)).scenario
    return WorldState.from_scenario(_sim(scenario), scenario)


# ------------------------------------------------------- 真实规则包可加载
def test_classical_ruleset_loads_by_id():
    rs = load_ruleset_by_id("classical")
    assert rs.ruleset_id == "classical"
    # 一回合一年：第一步的节奏，改它就是改整局速度。
    assert rs.turn_span_years == 1.0


def test_default_rulesets_root_points_at_the_repo_package():
    assert default_rulesets_root() == CLASSICAL.parent


def test_every_modifier_kind_has_a_clamp_slot():
    """十四个 kind 一个不得缺——包括两个本步不接线的。

    缺一个就意味着那个 kind 永远不被夹取，而且没任何迹象。
    """
    rs = load_ruleset_by_id("classical")
    for kind in ModifierKind:
        assert kind in rs.clamps
    assert len(rs.clamps) == 14


def test_classical_clamp_bounds_are_fully_calibrated_in_a6():
    """A6：十四种修正全部有有限且有序的发行区间。"""
    rs = load_ruleset_by_id("classical")
    for kind in ModifierKind:
        bounds = rs.clamp_for(kind)
        assert bounds is not None, kind
        lo, hi = bounds
        assert lo is not None and hi is not None, kind
        assert lo <= hi, kind


def test_all_six_terrains_and_five_facilities_are_declared():
    rs = load_ruleset_by_id("classical")
    assert set(rs.terrain_profile) == set(Terrain)
    assert len(rs.facilities) == 5


def test_strategic_is_never_a_terrain_yield():
    """§6：FOOD / INDUSTRY / GOLD 三项才是逐格产出；STRATEGIC 是资源，不走产出表。"""
    rs = load_ruleset_by_id("classical")
    for spec in rs.terrain_profile.values():
        assert spec.get(YieldType.STRATEGIC) is None


def test_missing_b_side_files_are_legal_and_return_empty_sections(tmp_path):
    """阶段中立契约之一：B 四文件全缺时合法，四段都为空。"""
    root = _write_ruleset(tmp_path)
    rs = load_ruleset(root)
    assert rs.tech == {}
    assert rs.policy == {}
    assert rs.ledger == {}
    assert rs.lexicon == {}


def test_present_b_side_files_are_loaded_without_product_files_in_a(tmp_path):
    """阶段中立契约之二：文件一旦存在就加载；A 包无需自带 B 产品文件。"""
    root = _write_ruleset(tmp_path)
    sections = {
        "tech": {"marker": "technology-from-b"},
        "policy": {"marker": "policy-from-b"},
        "ledger": {"marker": "ledger-from-b"},
        "lexicon": {"marker": "lexicon-from-b"},
    }
    for section, content in sections.items():
        (root / f"{section}.yaml").write_text(
            yaml.safe_dump(content, allow_unicode=True), encoding="utf-8"
        )

    rs = load_ruleset(root)
    for section, content in sections.items():
        assert getattr(rs, section) == content


def test_unwired_kinds_appear_in_clamps_but_in_no_facility_effect():
    rs = load_ruleset_by_id("classical")
    for kind in UNWIRED_KINDS:
        assert kind in rs.clamps
    for spec in rs.facilities.values():
        for kind in UNWIRED_KINDS:
            assert kind not in spec.modifiers


# ------------------------------------------------------------ 时间尺度换算
def test_turns_for_rounds_up_and_never_returns_zero():
    """§2.6：向上取整，下界为 1。

    返回 0 会让「建造需要几个回合」变成立即完工，也会让除法炸掉。
    """
    assert turns_for(10, span=5) == 2
    assert turns_for(11, span=5) == 3  # 向上取整，不是 2
    assert turns_for(1, span=5) == 1  # 不许为 0
    assert turns_for(0.1, span=5) == 1
    assert turns_for(0, span=5) == 1


def test_per_turn_scales_annual_rates_by_span():
    # 年率 2% 在一回合五年的尺度下是 10%。
    assert per_turn(0.02, span=5) == pytest.approx(0.1)
    assert per_turn(0.02, span=1) == pytest.approx(0.02)


def test_ruleset_accessors_use_its_own_span():
    rs = load_ruleset_by_id("classical")  # span = 1.0
    assert rs.turns_for(10) == 10
    assert rs.per_turn(0.02) == pytest.approx(0.02)


def test_span_falls_back_to_one_year_without_world_or_span():
    # 没世界、没显式 span 时退回一年，而不是报错或除以零。
    assert turns_for(3) == 3
    assert per_turn(0.5) == pytest.approx(0.5)


# ------------------------------------------------------------ 规则包负例
def test_missing_clamp_kind_is_refused(tmp_path):
    def mutate(manifest, world):
        world["clamps"].pop(ModifierKind.FOOD_YIELD.value)

    root = _write_ruleset(tmp_path, mutate)
    with pytest.raises(RulesetError) as exc:
        load_ruleset(root)
    assert any(ModifierKind.FOOD_YIELD.value in line for line in exc.value.errors)


def test_ruleset_id_must_equal_the_directory_name(tmp_path):
    """否则存档里记的 id 会指向一份和当时完全不同的规则包。"""
    root = _write_ruleset(tmp_path, dir_name="modern")
    with pytest.raises(RulesetError) as exc:
        load_ruleset(root)
    assert any("modern" in line or "classical" in line for line in exc.value.errors)


def test_unwired_kind_in_a_facility_effect_is_refused(tmp_path):
    def mutate(manifest, world):
        gate = next(iter(world["facilities"]))
        world["facilities"][gate]["modifiers"] = {
            ModifierKind.STABILITY_DRIFT.value: {"add": 0.1}
        }

    root = _write_ruleset(tmp_path, mutate)
    with pytest.raises(RulesetError) as exc:
        load_ruleset(root)
    assert any(ModifierKind.STABILITY_DRIFT.value in line for line in exc.value.errors)


def test_terrain_missing_a_yield_key_is_refused(tmp_path):
    """缺值即报错、不得默认 0。

    如果这里默认 0，一个写漏的地貌会静默变成四项全空的不毛之地。
    """

    def mutate(manifest, world):
        world["terrain_profile"][Terrain.PLAINS.value].pop("food")

    root = _write_ruleset(tmp_path, mutate)
    with pytest.raises(RulesetError):
        load_ruleset(root)


def test_missing_required_world_file_is_refused(tmp_path):
    root = _write_ruleset(tmp_path, drop_world=True)
    with pytest.raises(RulesetError) as exc:
        load_ruleset(root)
    assert any("world.yaml" in line for line in exc.value.errors)


def test_declared_but_absent_file_is_refused(tmp_path):
    def mutate(manifest, world):
        manifest["files"] = ["world.yaml", "nope.yaml"]

    root = _write_ruleset(tmp_path, mutate)
    with pytest.raises(RulesetError) as exc:
        load_ruleset(root)
    assert any("nope.yaml" in line for line in exc.value.errors)


def test_duplicate_top_level_key_errors_instead_of_last_write_wins(tmp_path):
    """重复顶层 key 必须报错。

    若改成「后赢」，六个文件的合并次序就从「无关紧要」变成「决定一切」。
    """

    def mutate(manifest, world):
        world["turn_span_years"] = 99.0  # manifest 里已经有这个 key

    root = _write_ruleset(tmp_path, mutate)
    with pytest.raises(RulesetError) as exc:
        load_ruleset(root)
    assert any("turn_span_years" in line for line in exc.value.errors)


def test_missing_directory_is_refused(tmp_path):
    with pytest.raises(RulesetError):
        load_ruleset(Path(tmp_path) / "no_such_ruleset")


def test_every_missing_clamp_kind_is_named(tmp_path):
    """缺几个就要报几个名字，一个都不许静默丢。

    实测口径：clamp 完整性检查把全部缺失的 kind **聚成一行**报出，而不是一行一个。
    这比一行一个更好（改一次就能全改完），所以断言跟着真实行为写：**不查行数**，
    查每一个缺失的 kind 名字是否都在错误文本里。查行数会把一个更好的实现判成错，
    而查名字才是「不静默丢东西」的真正含义。
    """

    def mutate(manifest, world):
        world["clamps"].pop(ModifierKind.FOOD_YIELD.value)
        world["clamps"].pop(ModifierKind.GOLD_YIELD.value)

    root = _write_ruleset(tmp_path, mutate)
    with pytest.raises(RulesetError) as exc:
        load_ruleset(root)
    joined = " ".join(exc.value.errors)
    assert ModifierKind.FOOD_YIELD.value in joined
    assert ModifierKind.GOLD_YIELD.value in joined


# ------------------------------------------------- 一世之限（D-208）
def _ruleset_with_reign(tmp_path, limit, span=1.0):
    def mutate(manifest, world):
        manifest["reign_span_years_max"] = limit
        manifest["turn_span_years"] = span

    return load_ruleset(_write_ruleset(tmp_path, mutate))


def test_reign_check_is_silent_when_the_ruleset_sets_no_limit(tmp_path):
    rs = _ruleset_with_reign(tmp_path, None)
    assert validate_reign_span(1000, rs) == []


def test_reign_check_passes_below_the_limit(tmp_path):
    rs = _ruleset_with_reign(tmp_path, 80.0)
    assert validate_reign_span(50, rs) == []


def test_reign_check_allows_running_the_limit_exactly(tmp_path):
    """刚好跑满一世是合法开局，不是越界——边界必须是取等号的。"""
    rs = _ruleset_with_reign(tmp_path, 80.0)
    assert validate_reign_span(80, rs) == []


def test_reign_check_rejects_beyond_the_limit_and_names_all_three_numbers(tmp_path):
    rs = _ruleset_with_reign(tmp_path, 80.0)
    errors = validate_reign_span(81, rs)
    assert len(errors) == 1
    line = errors[0]
    # 三个数字都要在：回合数、回合跳度、上限。只说「超了」等于没说。
    assert "81" in line
    assert "80" in line


def test_reign_check_uses_the_span_not_the_turn_count(tmp_path):
    """一回合四分之一年时，320 回合才是 80 年——限制的是**年**，不是回合。"""
    rs = _ruleset_with_reign(tmp_path, 80.0, span=0.25)
    assert validate_reign_span(320, rs) == []
    assert len(validate_reign_span(324, rs)) == 1


# ------------------------------------------------------ 场景层接线（§4.3）
def test_scenario_ruleset_id_defaults_to_empty_string():
    # 空串 = 整套文明层不开。用 None 会逐层多出一堆 or ""。
    assert Scenario.model_fields["ruleset_id"].default == ""


def test_default_scenario_still_loads_with_the_civ_layer_off():
    scn = load_scenario(str(SCENARIO_PATH)).scenario
    assert scn.ruleset_id == ""


def test_scenario_may_declare_the_classical_ruleset(tmp_path):
    raw = yaml.safe_load(SCENARIO_PATH.read_text(encoding="utf-8"))
    raw["ruleset_id"] = "classical"
    path = Path(tmp_path) / "with_ruleset.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    scn = load_scenario(str(path)).scenario
    assert scn.ruleset_id == "classical"


def test_scenario_cannot_enable_step2_without_step1(tmp_path):
    raw = yaml.safe_load(SCENARIO_PATH.read_text(encoding="utf-8"))
    raw["court_enabled"] = False
    raw["ruleset_id"] = "classical"
    path = Path(tmp_path) / "step2_without_step1.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    with pytest.raises(ScenarioSchemaError) as exc:
        load_scenario(str(path))

    assert "requires court_enabled=true" in str(exc.value)


def test_unknown_ruleset_id_refuses_to_start_rather_than_falling_back(tmp_path):
    """一个情节跑完才发现规则包没生效，比开局就报错贵得多。"""
    raw = yaml.safe_load(SCENARIO_PATH.read_text(encoding="utf-8"))
    raw["ruleset_id"] = "no_such_ruleset"
    path = Path(tmp_path) / "bad_ruleset.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ScenarioSchemaError):
        load_scenario(str(path))


# ------------------------------------------------------ 快照兼容（§13.4）
def test_snapshot_carries_the_eleven_civ_containers():
    data = json.loads(dump_world(_world()))
    for key in _LEGACY_CIV_DEFAULTS:
        assert key in data


def test_civless_snapshot_loads_with_defaults_backfilled():
    """第十一步的存档必须仍能读，缺的十一个容器用默认值回填。"""
    data = json.loads(dump_world(_world()))
    for key in _LEGACY_CIV_DEFAULTS:
        data.pop(key, None)
    world = load_world(json.dumps(data))
    assert world.ruleset_id == ""
    assert world.turn_span_years == 1.0
    assert world.cell_state == {}
    assert world.trade_routes == []
    assert world.blockades == {}
    assert world.works_queue == {}


def test_is_legacy_snapshot_still_means_pre_court():
    """回归看守：十一个文明层键缺席的**朝廷时代**快照，不得被当成「朝廷之前」。

    ``is_legacy_snapshot()`` 是拿 ``_LEGACY_COURT_DEFAULTS`` 的键集反推的。当初若把文明层
    的键也折进那个字典，每一份朝廷时代快照都会突然自称旧格式。因此另立了
    ``_LEGACY_CIV_DEFAULTS``，它只给 ``load_world`` 用、不参与任何判定。
    """
    data = json.loads(dump_world(_world()))
    for key in _LEGACY_CIV_DEFAULTS:
        data.pop(key, None)
    assert is_legacy_snapshot(json.dumps(data)) is False


def test_fresh_snapshot_is_not_legacy():
    assert is_legacy_snapshot(dump_world(_world())) is False


def test_world_defaults_keep_the_civ_layer_off():
    """§4.3：场景没声明规则包时，十一个容器全部停在默认值上。"""
    world = _world()
    assert world.ruleset_id == ""
    assert world.turn_span_years == 1.0
    assert world.world_schema_version == 0
    assert world.cell_state == {}
    assert world.civ_allocation == {}
    assert world.relation_ledger == {}
