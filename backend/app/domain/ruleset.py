"""规则包 schema 与多文件合并加载（冻结契约 §三、§4.3）。

目录布局（一个规则包一个目录，双方各写自己的文件，互不覆盖）：

    scenarios/rulesets/<ruleset_id>/
        manifest.yaml   ← A 写（包元数据：回合跳尺度、声明哪些文件属于本包）
        world.yaml      ← A 写（地形产出、设施、clamp 表、世界层旋钮）
        tech.yaml       ← B 写
        policy.yaml     ← B 写
        ledger.yaml     ← B 写
        lexicon.yaml    ← B 写

三条硬规矩：
  1. 同一个顶层 key 在两个文件里都出现 = **报错**，且错误信息必须同时点名
     两个文件和那个 key——静默后赢会让两侧各自调参而不知道被盖了。
  2. B 的四个文件**缺失是合法的**（A 先到，B 未到），除非 manifest 里声明了它。
  3. 校验失败就**拒绝开局**，绝不静默回退到默认值——一个情节跑完才发现规则包
     没生效，比开局就报错贵得多。

平衡数值一律写 ``~``（YAML null）直到 A6 调参：本阶段只验证结构与管道，
提前填数只会产生“看起来已调好”的假象。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.domain.enums import FacilityKind, Terrain, YieldType
from app.domain.modifiers import UNWIRED_KINDS, ModifierKind

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.world import WorldState

MANIFEST_FILE = "manifest.yaml"
# A 侧文件（本包必须存在）
A_SIDE_FILES: tuple[str, ...] = ("world.yaml",)
# B 侧文件（缺失合法，除非 manifest 声明）
B_SIDE_FILES: tuple[str, ...] = ("tech.yaml", "policy.yaml", "ledger.yaml", "lexicon.yaml")

# —— 六文件合并顺序（冻结）：
#     manifest.yaml → world.yaml → tech.yaml → policy.yaml → ledger.yaml → lexicon.yaml
# 由上面两个**有序元组**与 ``load_ruleset`` 里的逐个遍历共同保证，不靠
# ``os.listdir`` 的文件系统顺序——后者在不同机器上不一样，会直接毁掉可复现性。
#
# 但要紧的是：**顺序不影响语义**。同一个顶层 key 在两个文件里都出现即报错
# （``_merge`` 的第一条规矩，不后赢），所以没任何 key 会因为换了加载次序而变值。
# 顺序在这里只决定**错误行的先后**，以及 B 的四个文件各自挂在同名段下时的
# 遍历次序。假如哪天改成「后赢」，这个顺序就会从「无关紧要」变成「决定一切」——
# 那正是不得不报错的理由。


class RulesetError(ValueError):
    """规则包不合法。批量携带全部错误行，与 ``ScenarioSchemaError`` 同风格。"""

    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors) if self.errors else "ruleset invalid")


class _RBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClampSpec(_RBase):
    """一个 ModifierKind 的聚合上下限。``None`` = 不夹。"""

    min: float | None = None
    max: float | None = None


class TerrainYieldSpec(_RBase):
    """一种地形的基础格产出与设施位（文档 A §6.2 的 ``terrain_profile`` 每项）。

    四项均可为 ``~``（A2 接线、A6 调参），但**缺值即报错、不得默认 0**：
    默认 0 会让一个忘写的地形静默变成荒地，而这种错要到调平期才能被发现。
    """

    # 四个字段故意**不给默认值**：pydantic 下 ``float | None`` 不带默认即
    # 「键必填、值可为 null」，正好是上方文档字符串承诺的语义。若写成 ``= None``，
    # 漏写一个地形只会静默变成四项全空的荒地——而那正是本类声称要拦的错。
    food: float | None
    industry: float | None
    gold: float | None
    facility_slots: int | None  # 该地形的设施位总数

    def get(self, yield_type: YieldType) -> float | None:
        """取一类产出。``STRATEGIC`` 永远返回 ``None``——战略资源**不是地形派生量**，
        它是写在地图上的地理常量（``CellState.resource``）。这里用 ``.get()`` 而非
        下标，因为下标会在遍历 ``YieldType`` 四个成员时抛 ``KeyError``。
        """
        return {
            YieldType.FOOD: self.food,
            YieldType.INDUSTRY: self.industry,
            YieldType.GOLD: self.gold,
        }.get(yield_type)


class FacilitySpec(_RBase):
    """一种设施的建造代价与效果。效果一律走修正栈，不得直接改引擎。"""

    build_years: float | None = None
    gold_cost: int | None = None
    industry_cost: int | None = None
    # kind -> {add, mul}，A4 落地时转成 Modifier（source=FACILITY）。
    modifiers: dict[ModifierKind, dict[str, float]] = Field(default_factory=dict)


class PopulationSpec(_RBase):
    """人口层旋钮（文档 A §七）。全部可为 ``~``：A3 接管道，A6 填数值。

    与 ``TerrainYieldSpec`` 不同，这里的字段**带默认 ``None``**：地形表漏写一种地形
    会让那类格静默变荒地，所以必顶写；人口旋钮漏写只会让人口层整体不动，
    而「不动」是 A3 交付时的正常状态（``classical`` 里这一整块全是 ``~``）。
    任一必需值为空 → 本层全程 no-op，不报错、也不猜数。
    """

    # 年增长率。目标量级 1.5%–3%（文档 A §7.5：按游戏性填，不按史实）。
    base_growth_per_year: float | None = None
    # 人年口粮。三条旧欠账（民食需求公式、``FINANCE_FOOD``、内政粮口判断）共用它。
    food_per_capita_per_year: float | None = None
    # unrest 对增长的折扣系数。
    unrest_growth_penalty: float | None = None
    # 单年饥荒人口损失上限。向下一侧按史实量级：10%–15%（§7.5）。
    famine_loss_max_per_year: float | None = None
    # 饥荒损失里「外流」占比，其余为死亡。无处可去时外流全转死亡。
    migration_share: float | None = None
    # 交战格 / 被占格的年人口损损率（AFTERMATH ①）。
    war_loss_per_year: float | None = None
    # 各地形的格承载上限。另立一张表，**不**往 ``TerrainYieldSpec`` 加第五个字段
    # （见 D-140）。缺地形或值为空 → 那类格不受拥挤率限制。
    cap_per_terrain: dict[Terrain, float | None] = Field(default_factory=dict)


class ConstructionSpec(_RBase):
    """建设层旋钮（文档 A §八）。与 ``PopulationSpec`` 同例：全部可为 ``~``，
    A4 接管道、A6 填数值；任一必需值为空 → 本层全程 no-op。

    [D-144] 这里**没有**「单回合投入上限」旋钮。§8.2 要求「单个工程单回合投入
    上限由规则包定」，而该上限已可由 ``FacilitySpec`` 的 ``industry_cost`` 与
    ``build_years`` 派生（``总需求 ÷ turns_for(build_years)``）。再加一个独立旋钮
    就会出现两个可互相矛盾的真源，且 A6 得同时标定两处才自洽。

    两个概率都是**年率**，经 ``per_turn()`` 换算到回合；``turn_span_years = 1``
    时两者相等，所以这个方向错误在 ``classical`` 包里测不出来（§8.5）。
    """

    # 交战格上已建成设施的年损毁概率（AFTERMATH ①）。
    facility_damage_chance_per_year: float | None = None
    # 交战格上在建工程被打断的年概率。已投入产能不退——打断的工期就是打断了。
    order_interrupt_chance_per_year: float | None = None


class TradeSpec(_RBase):
    """贸易层旋钮（文档 A §九）。与 ``PopulationSpec``、``ConstructionSpec`` 同例：
    全部可为 ``~``，A5 接管道、A6 填数值；任一必需值为空 → 本层全程 no-op。

    [D-A5-02] 这里**没有**「条约加成」旋钮。§9.1 的旁注写明「条约是必要条件，
    不是加成因子」：开启规则包后一对国家最多一条路线，而一条路线就对应一份
    TRADE 条约，条约数已由路线数承载。再开一个与 ``base_route_value`` 共线的
    因子，A6 无从分别标定两者——正是 D-144 要避免的那种反模式。

    [D-A5-03] 三态里只有 ``BLOCKADED`` 占旋钮。``OPEN`` 的 1.0 与 ``SEVERED``
    的 0 是**定义**不是旋钮：§9.3 规定 SEVERED 路线当回合即从 ``trade_routes``
    移除，根本走不到收入公式；而 OPEN 的「全额」就是基数本身。
    """

    # 单条路线的基准价值，收入公式的基数（§9.3）。
    base_route_value: float | None = None
    # 每多一步路程的价值增减。factor = max(0.0, 1.0 + 本值 × 步数)，
    # 步数 = len(path_cell_keys) - 1。正值 = 长路更值钱，负值 = 长路更亏耗；
    # 方向由 A6 裁定，并须写进 BALANCE_LEDGER.md（§9.4）。
    length_factor_per_step: float | None = None
    # 被封锁路线的收入折减系数（0.0 = 封死，1.0 = 封锁无效）。
    blockaded_income_factor: float | None = None


class Ruleset(_RBase):
    """一个完整规则包。``ruleset_id`` 为空串时整套文明层不开（§4.3）。"""

    ruleset_id: str = Field(min_length=1)
    # 一回合代表多少年。classical = 1.0；现代局可以是 0.25。
    turn_span_years: float = Field(gt=0.0)
    # 一世之上限（年）。与 max_turns 乘回合跳尺度后做跨检；A6 填 60–80。
    reign_span_years_max: float | None = None
    # §5.5：封锁目标投影最多列几个。属世界层旋钮，写在 world.yaml。
    max_blockade_targets_listed: int | None = None
    # D-212：君主对内政拨付的两档倍率。值只住规则包，拨付引擎不得硬编码。
    works_grant_factor_adopted: float = Field(ge=0.0)
    works_grant_factor_partial: float = Field(ge=0.0)
    clamps: dict[ModifierKind, ClampSpec] = Field(default_factory=dict)
    # YAML 键名与文档 A §6.2 逐字对齐：``terrain_profile``（不是 terrain_yields）。
    terrain_profile: dict[Terrain, TerrainYieldSpec] = Field(default_factory=dict)
    facilities: dict[FacilityKind, FacilitySpec] = Field(default_factory=dict)
    # 人口层旋钮（§七）。整块可缺：缺即人口层不动。
    population: PopulationSpec = Field(default_factory=PopulationSpec)
    # 建设层旋钮（§八）。整块可缺：缺即建设层不动。
    construction: ConstructionSpec = Field(default_factory=ConstructionSpec)
    # 贸易层旋钮（§九）。整块可缺：缺即贸易层不动。
    trade: TradeSpec = Field(default_factory=TradeSpec)
    # ---- B 的四段。A 只搬运不解释，因此故意保持为不透明 dict。
    tech: dict[str, Any] = Field(default_factory=dict)
    policy: dict[str, Any] = Field(default_factory=dict)
    ledger: dict[str, Any] = Field(default_factory=dict)
    lexicon: dict[str, Any] = Field(default_factory=dict)

    # -------------------------------------------------------------- 访问器
    def clamp_for(self, kind: ModifierKind) -> tuple[float | None, float | None] | None:
        """返回 ``(min, max)``；未声明则 ``None``（= 不夹）。"""
        spec = self.clamps.get(kind)
        if spec is None:
            return None
        if spec.min is None and spec.max is None:
            return None
        return (spec.min, spec.max)

    def per_turn(self, annual_rate: float) -> float:
        """年率 → 回合率（**乘** 回合跳尺度）。"""
        return annual_rate * self.turn_span_years

    def turns_for(self, years: float) -> int:
        """年数 → 回合数（**除** 回合跳尺度，向上取整，下限 1）。"""
        return turns_for(years, span=self.turn_span_years)


# ------------------------------------------------------------------ 时间换算
def _resolve_span(world: "WorldState | None", span: float | None) -> float:
    if span is not None:
        if span <= 0:
            raise ValueError(f"turn_span_years must be > 0, got {span}")
        return float(span)
    if world is not None:
        ruleset = getattr(world, "ruleset", None)
        if ruleset is not None:
            return float(ruleset.turn_span_years)
        value = getattr(world, "turn_span_years", None)
        if value:
            return float(value)
    # 无规则包时退回 1 回合 = 1 年，与 v1.46 旧行为一致。
    return 1.0


def per_turn(
    annual_rate: float,
    world: "WorldState | None" = None,
    *,
    span: float | None = None,
) -> float:
    """年率转回合率。``per_turn(0.02, span=5) == 0.1``。

    一切“每年”语义的比率都必须经本函数，不得在引擎里写裸年率：
    回合跳尺度一改，没经过本函数的那几处就会默默跑错。
    """
    return annual_rate * _resolve_span(world, span)


def turns_for(
    years: float,
    world: "WorldState | None" = None,
    *,
    span: float | None = None,
) -> int:
    """年数转回合数，向上取整。``turns_for(10, span=5) == 2``。

    **永不返回 0**：``turns_for(1, span=5) == 1``。返回 0 会让“建造需 1 年、
    一回合 5 年”退化成即时完工，进而让建造队列整条失效。
    """
    turns = math.ceil(years / _resolve_span(world, span))
    return max(1, int(turns))


# ------------------------------------------------------------------ 多文件合并加载
def _read_yaml(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RulesetError([f"{path.name}: root must be a mapping, got {type(raw).__name__}"])
    return raw


def _merge(
    merged: dict[str, Any],
    origin: dict[str, str],
    incoming: dict[str, Any],
    filename: str,
    errors: list[str],
) -> None:
    """顶层 key 合并。重复 key 不后赢，直接记错并同时点名两个文件。"""
    for key, value in incoming.items():
        if key in merged:
            errors.append(
                f"duplicate ruleset key {key!r}: declared in both "
                f"{origin[key]!r} and {filename!r}"
            )
            continue
        merged[key] = value
        origin[key] = filename


def load_ruleset(root: str | Path) -> Ruleset:
    """从一个规则包目录加载并合并全部文件。

    异常：``RulesetError``（目录缺失 / manifest 缺失 / key 冲突 / 声明的文件缺失 /
    未接线 kind 出现 / schema 不合法）。绝不静默回退。
    """
    root_path = Path(root)
    if not root_path.is_dir():
        raise RulesetError([f"ruleset directory not found: {root_path}"])
    manifest_path = root_path / MANIFEST_FILE
    if not manifest_path.exists():
        raise RulesetError([f"{MANIFEST_FILE} not found in ruleset directory {root_path}"])

    errors: list[str] = []
    manifest = _read_yaml(manifest_path)
    declared = manifest.pop("files", None) or []
    if not isinstance(declared, list):
        raise RulesetError([f"{MANIFEST_FILE}: 'files' must be a list of file names"])

    merged: dict[str, Any] = {}
    origin: dict[str, str] = {}
    _merge(merged, origin, manifest, MANIFEST_FILE, errors)

    # 声明了就必须在；没声明的 B 侧文件缺失是合法的。
    for name in declared:
        if not (root_path / str(name)).exists():
            errors.append(
                f"{MANIFEST_FILE} declares {name!r} but the file is missing from {root_path}"
            )

    for name in A_SIDE_FILES:
        path = root_path / name
        if not path.exists():
            errors.append(f"required world-layer file {name!r} is missing from {root_path}")
            continue
        _merge(merged, origin, _read_yaml(path), name, errors)

    for name in B_SIDE_FILES:
        path = root_path / name
        if not path.exists():
            continue  # B 未到，合法
        section = name[: -len(".yaml")]
        content = _read_yaml(path)
        # B 的文件整体挂在同名段下，与 A 的顶层 key 物理隔离，互不可能覆盖。
        _merge(merged, origin, {section: content}, name, errors)

    if errors:
        raise RulesetError(errors)

    # §2.4：两个不接线的 kind 只允许出现在 clamp 表里，出现在设施效果里即报错。
    for fac_name, fac in (merged.get("facilities") or {}).items():
        for kind_name in (fac or {}).get("modifiers", {}) or {}:
            if kind_name in {k.value for k in UNWIRED_KINDS}:
                errors.append(
                    f"facility {fac_name!r} declares modifier kind {kind_name!r}, "
                    "which is not wired in this step (契约 §2.4)"
                )

    # §2.4：clamp 表必须声明**全部 14 个** kind，缺一即加载报错。两个不接线的 kind
    # 也必须在表里（允许值为 ``~``）——否则第三步接线时就没人知道这两道门锁在哪儿。
    declared_clamps = set((merged.get("clamps") or {}).keys())
    missing_clamps = sorted(k.value for k in ModifierKind if k.value not in declared_clamps)
    if missing_clamps:
        errors.append(
            "clamps table must declare every ModifierKind; missing: "
            + ", ".join(missing_clamps)
        )

    # §4.3 第五条：manifest 里的 ``ruleset_id`` 必须与目录名一致。不自校的话，存档里
    # 记的 id 会指向一份和当时完全不同的规则包，而回放时看不出任何异常。
    declared_id = merged.get("ruleset_id")
    if not declared_id:
        errors.append(f"{MANIFEST_FILE} must declare a non-empty 'ruleset_id'")
    elif str(declared_id) != root_path.name:
        errors.append(
            f"{MANIFEST_FILE}: ruleset_id {declared_id!r} does not match "
            f"directory name {root_path.name!r}"
        )

    if errors:
        raise RulesetError(errors)

    try:
        return Ruleset.model_validate(merged)
    except ValidationError as exc:
        raise RulesetError(
            [f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()]
        ) from exc


def default_rulesets_root() -> Path:
    """仓库自带的规则包根目录：``<repo>/scenarios/rulesets``。"""
    return Path(__file__).resolve().parents[3] / "scenarios" / "rulesets"


def load_ruleset_by_id(ruleset_id: str, root: str | Path | None = None) -> Ruleset:
    """按 id 加载规则包。``ruleset_id`` 为空串时报错（调用方应自己先判空）。"""
    if not ruleset_id:
        raise RulesetError(["ruleset_id is empty; civilisation layer is disabled"])
    base = Path(root) if root is not None else default_rulesets_root()
    return load_ruleset(base / ruleset_id)


__all__ = [
    "A_SIDE_FILES",
    "B_SIDE_FILES",
    "MANIFEST_FILE",
    "ClampSpec",
    "FacilitySpec",
    "Ruleset",
    "RulesetError",
    "ConstructionSpec",
    "PopulationSpec",
    "TerrainYieldSpec",
    "default_rulesets_root",
    "load_ruleset",
    "load_ruleset_by_id",
    "per_turn",
    "turns_for",
]
