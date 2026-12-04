"""施工文档 §11.9 / §11.15 定义的四组常量块（Pydantic 模型）。

与 domain/models.py 分离，以避免与预重置未同步的写入冲突。
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.court import COURT_SEAT_ORDER, CourtSeat


class _CBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _require_every_seat(mapping: dict[CourtSeat, int], field_name: str) -> None:
    """校验一个按席位索引的常量表是否覆盖五席。

    Args:
        mapping: 待校验的映射（键为 :class:`CourtSeat`）。
        field_name: 字段名，用于拼接错误信息。

    Returns:
        None。校验通过时无返回值。

    Raises:
        ValueError: 缺席位时抛出，错误信息列出缺哪几席。
    """
    missing = [seat.value for seat in COURT_SEAT_ORDER if seat not in mapping]
    if missing:
        raise ValueError(f"{field_name} must cover every court seat; missing: {missing}")


class EconomyConstants(_CBase):
    occupied_yield: float = Field(ge=0.0)  # 施工文档冻结 0.35
    tax_industry_weight: float = Field(ge=0.0)
    tax_stability_weight: float = Field(ge=0.0)
    tax_exhaustion_penalty: float = Field(ge=0.0)
    food_per_pop: float = Field(ge=0.0)
    food_per_troop: float = Field(ge=0.0)
    upkeep_per_troop: float = Field(ge=0.0)
    upkeep_front_multiplier: float = Field(ge=0.0)
    trade_bonus_rate: float = Field(ge=0.0)
    trade_bonus_max_treaties: int = Field(ge=0)
    # v1.20 第二步：战时税收折扣（开战期间 tax_income × (1 - 本值)）。
    wartime_tax_penalty: float = Field(default=0.15, ge=0.0, le=1.0)
    # v1.23 收尾（修复项 3）：前线补给的真实支出。§34.1 的症结是「攻城略地
    # 不如在家攒钱」：v1.20 把前线军费改成只收「超出平时的那一部分」后，
    # 把兵顶在前线几乎不花钱。这几项把前线补给重新变成硬成本，且随前线
    # 长度递增——战线拉得越开，后勤越贵。
    front_supply_gold_per_troop: float = Field(default=0.015, ge=0.0)
    front_supply_food_per_troop: float = Field(default=0.03, ge=0.0)
    # 每一个本国侧前线边境格带来的后勤开销加成（乘在上面两项上）。
    front_supply_length_overhead: float = Field(default=0.04, ge=0.0)
    # 后勤加成的上限倍率，防止超长战线把国库一回合清零。
    front_supply_overhead_max: float = Field(default=2.50, ge=1.0)


class MilitaryConstants(_CBase):
    mobilize_ratio_default: float = Field(ge=0.0, le=1.0)
    mobilize_ratio_min: float = Field(ge=0.0, le=1.0)
    mobilize_ratio_max: float = Field(ge=0.0, le=1.0)
    mobilize_cost_per_troop: float = Field(ge=0.0)
    mobilize_stability_cost: float = Field(ge=0.0, le=1.0)
    logistics_troop_unit: int = Field(gt=0)
    move_cost_per_troop: float = Field(ge=0.0)
    fortify_cost_base: int = Field(ge=0)
    raid_supply_factor: float = Field(ge=0.0)
    raid_supply_factor_with_recon: float = Field(ge=0.0)


class PoliticsConstants(_CBase):
    # v1.23 收尾（§35.5）：已停用。绝对伤亡口径（每千人）在格层战争下彻底失效：
    # 单格战斗伤亡常为两位数，乘出来的增量在小数点后四位，直接被无战时的
    # 自然衰减吃掉。保留字段仅为兼容已有场景 YAML（本类 extra="forbid"，
    # 删字段会让所有场景文件加载失败），引擎不再读它。
    exhaustion_per_1k_losses: float = Field(ge=0.0)
    # v1.23 收尾（修复项 4）：疲劳的伤亡项改为「伤亡占常备军比例」。
    # 增量 = 本值 x (本回合伤亡 / 战前常备军)。取 1.20 意味着：一回合打没了
    # 10% 的常备军，疲劳 +0.12——大国小国同一把尺，不再是兵越多越不疼。
    exhaustion_per_casualty_ratio: float = Field(default=1.20, ge=0.0)
    exhaustion_per_lost_region: float = Field(ge=0.0)
    exhaustion_decay_no_combat: float = Field(ge=0.0)
    # v1.20 第二步：处于 ACTIVE 战争的每回合固定疲劳增量。取值需大于
    # exhaustion_decay_no_combat，否则「宣而不战」仍会净衰减到 0。
    exhaustion_per_war_turn: float = Field(default=0.03, ge=0.0, le=1.0)
    strained_stability: float = Field(ge=0.0, le=1.0)
    crisis_stability: float = Field(ge=0.0, le=1.0)
    strained_exhaustion: float = Field(ge=0.0, le=1.0)
    crisis_exhaustion: float = Field(ge=0.0, le=1.0)
    occupation_cost_per_pop: float = Field(ge=0.0)
    occupation_unrest_interval: int = Field(ge=1)


class PeaceConstants(_CBase):
    reparations_max_ratio: float = Field(ge=0.0, le=1.0)
    overreach_extra_regions: int = Field(ge=0)
    overreach_reputation_penalty: float = Field(ge=0.0)
    overreach_reputation_penalty_max: float = Field(ge=0.0)
    regime_pressure_stability_cost: float = Field(ge=0.0, le=1.0)
    # Step 6 追加：外交信誉惩罚常量（无 §11 明确裁定，暂存 peace_constants 内）
    break_treaty_reputation_penalty: float = Field(ge=0.0, le=1.0)
    call_to_arms_reject_reputation_penalty: float = Field(ge=0.0, le=1.0)


# --------------------------------------------------------------------------
# 五席朝廷常量（施工文档 §4.4）
#
# §2.9 不变量：新数值一律不写死在引擎，全部来自 ``CourtConstants``。
# §4.4 末句：「生产场景不得出现 null」——因此下面所有数值字段都是**必填无默认**：
# 设计没给值就加载失败，好过静默地拿一个编造的默认值去跑。
# --------------------------------------------------------------------------
class CourtTrustConstants(_CBase):
    """信任均为可解释加减（施工文档 §4.4 / §10.2；§2.7：不得存在隐藏乘数）。"""

    initial: float
    minimum: float
    maximum: float
    hit_increment: float = Field(ge=0.0)
    miss_decrement: float = Field(ge=0.0)
    forgetting_rate: float = Field(ge=0.0, le=1.0)
    band_edges: list[float] = Field(min_length=1)
    dereliction_threshold: float

    @model_validator(mode="after")
    def _bounds_are_ordered(self) -> "CourtTrustConstants":
        if self.minimum > self.maximum:
            raise ValueError("trust minimum must not exceed maximum")
        if not self.minimum <= self.initial <= self.maximum:
            raise ValueError("trust initial must lie within [minimum, maximum]")
        if not self.minimum <= self.dereliction_threshold <= self.maximum:
            raise ValueError("dereliction_threshold must lie within [minimum, maximum]")
        if list(self.band_edges) != sorted(self.band_edges):
            raise ValueError("trust band_edges must be sorted ascending")
        return self


class CourtInsubordinationConstants(_CBase):
    """阳奉阴违的触发阈值与概率（施工文档 §4.4 / §9.2）。

    这三个值属于上帝视角，不得随纪要或 ``/court-state`` 下发给玩家（§10.2 / §17.3）。
    """

    low_trust_threshold: float
    high_obsession_threshold: float = Field(ge=0.0, le=1.0)
    probability: float = Field(ge=0.0, le=1.0)


class CourtDeviationConstants(_CBase):
    """四种偏移的幅度（施工文档 §4.4 / §9.3）。"""

    war_commitment_step: float = Field(ge=0.0, le=1.0)
    finance_allocation_step_down: float = Field(ge=0.0, le=1.0)
    foreign_acceptance_penalty: float = Field(ge=0.0, le=1.0)
    interior_undermobilize_ratio: float = Field(gt=0.0, lt=1.0)
    interior_deferred_stability_cost: float = Field(ge=0.0, le=1.0)


class CourtPersonnelConstants(_CBase):
    """任期、候补选择与换人后的信任重置（施工文档 §4.4 / §11）。"""

    tenure_turns_by_seat: dict[CourtSeat, int]
    candidate_selection_strategy: str = Field(min_length=1)
    trust_on_replacement: float

    @model_validator(mode="after")
    def _tenure_covers_every_seat(self) -> "CourtPersonnelConstants":
        _require_every_seat(dict(self.tenure_turns_by_seat), "tenure_turns_by_seat")
        for seat, turns in self.tenure_turns_by_seat.items():
            if turns <= 0:
                raise ValueError(
                    f"tenure_turns_by_seat[{seat.value}] must be positive, got {turns}"
                )
        return self


class CourtPredictionConstants(_CBase):
    """预测应验的误差、观察窗口与逾期规则（施工文档 §4.4 / §10.2）。"""

    tolerance: float = Field(ge=0.0)
    observation_window_turns: int = Field(ge=1)
    overdue_turns: int = Field(ge=1)


class CourtCallBudgetConstants(_CBase):
    """单席输入/输出 token 上限与修复次数（施工文档 §4.4 / §6.2 / §12.2）。

    ``max_structural_repairs_per_seat`` 是**结构性定值**：施工文档 §5.3 与 §12.2
    反复写明「一席一回合只修一次」，因此锁死为 1，不允许场景改成别的值。
    """

    input_tokens_by_seat: dict[CourtSeat, int]
    output_tokens_by_seat: dict[CourtSeat, int]
    max_structural_repairs_per_seat: int = 1

    @model_validator(mode="after")
    def _budgets_cover_every_seat(self) -> "CourtCallBudgetConstants":
        _require_every_seat(dict(self.input_tokens_by_seat), "input_tokens_by_seat")
        _require_every_seat(dict(self.output_tokens_by_seat), "output_tokens_by_seat")
        for name in ("input_tokens_by_seat", "output_tokens_by_seat"):
            for seat, budget in getattr(self, name).items():
                if budget <= 0:
                    raise ValueError(f"{name}[{seat.value}] must be positive, got {budget}")
        if self.max_structural_repairs_per_seat != 1:
            raise ValueError(
                "max_structural_repairs_per_seat is fixed at 1 by 施工文档 §5.3/§12.2, got "
                f"{self.max_structural_repairs_per_seat}"
            )
        return self


class CourtConstants(_CBase):
    """五席朝廷的全部可调数值（施工文档 §4.4）。

    ``court_enabled=true`` 时本块必须由场景完整提供（§4.3 加载期校验）。
    """

    trust: CourtTrustConstants
    insubordination: CourtInsubordinationConstants
    deviation: CourtDeviationConstants
    personnel: CourtPersonnelConstants
    prediction: CourtPredictionConstants
    call_budget: CourtCallBudgetConstants


COURT_CONSTANTS_V1_STRATEGY: str = "seeded"
"""首版候补选拔策略：按确定性种子取模，而不是永远拿候补池第一个人。

``first_eligible`` 会让同一场景的接任顺序完全固定，多局之后玩家能背下来；
``seeded`` 仍然是确定性的（同种子同结果，§2.7），但不同存档会长出不同的朝廷。
"""


def court_constants_v1() -> CourtConstants:
    """五席朝廷的**首版数值**（施工文档 附录 A.4 / C-02）。

    C-02 把 ``CourtConstants`` 定为全字段必填、无默认值，并把「首版数值」排到
    Commit 7。本工厂函数就是那份数值，它**不会**被自动写进任何场景：
    写入 ``default_world.yaml`` 与翻开 ``court_enabled`` 属于 Commit 10（§17.3）。
    现阶段只给测试与未来的场景作者当基线。

    数值取舍理由：

    - **信任**：升降对称（0.05），遗忘率 0.1 向 0.5 回归。持续全对的不动点约 0.83，
      持续全错的不动点约 0.17，刚好跨过 ``dereliction_threshold=0.15``：
      平庸不会被罢免，持续说错会。
    - **阿谀奉阵**：低信任 0.4 、高执念 0.6 、触发概率 0.35——够玩家看得见，
      又不至于让命令层变成抽奖。
    - **任期**：四臣 12–14 回合，君主 24 回合。以 50 回合一局计，一局约换 3–4 任
      大臣、1 任君主；场景作者据此准备候补池大小。

    Returns:
        一份全新的 :class:`CourtConstants`（每次调用都是新对象，可安全修改）。
    """
    all_seats = list(CourtSeat)
    return CourtConstants(
        trust=CourtTrustConstants(
            initial=0.5,
            minimum=0.0,
            maximum=1.0,
            hit_increment=0.05,
            miss_decrement=0.05,
            forgetting_rate=0.1,
            band_edges=[0.3, 0.7],
            dereliction_threshold=0.15,
        ),
        insubordination=CourtInsubordinationConstants(
            low_trust_threshold=0.4,
            high_obsession_threshold=0.6,
            probability=0.35,
        ),
        deviation=CourtDeviationConstants(
            war_commitment_step=0.10,
            finance_allocation_step_down=0.30,
            foreign_acceptance_penalty=0.20,
            interior_undermobilize_ratio=0.50,
            interior_deferred_stability_cost=0.02,
        ),
        personnel=CourtPersonnelConstants(
            tenure_turns_by_seat={
                CourtSeat.WAR_MINISTER: 12,
                CourtSeat.FINANCE_MINISTER: 14,
                CourtSeat.FOREIGN_MINISTER: 12,
                CourtSeat.INTERIOR_MINISTER: 14,
                CourtSeat.MONARCH: 24,
            },
            candidate_selection_strategy=COURT_CONSTANTS_V1_STRATEGY,
            trust_on_replacement=0.5,
        ),
        prediction=CourtPredictionConstants(
            tolerance=0.05,
            observation_window_turns=3,
            overdue_turns=5,
        ),
        call_budget=CourtCallBudgetConstants(
            input_tokens_by_seat={s: 1200 for s in all_seats},
            output_tokens_by_seat={s: 600 for s in all_seats},
            max_structural_repairs_per_seat=1,
        ),
    )


# —— v2.0 第二步 · 回合数上限（§6.1）。
# 旧值 50 是「一回合一年、一局五十年」时代的硬上限。本步把「回合」与「年」
# 解耦后，0.25 年/回合的规则包需要四倍回合数才能演完同样的年数，50 会直接卡死它。
#
# **只抬上限，不动默认值**：``Simulation.max_turns`` 仍然默认 50，所以旧场景、
# 旧快照、旧基线零行为变化。DDL 也不动（列类型本来就装得下）。
#
# 注意：``api/simulations.py`` 里还有一处同义的硬编码，但那是 B 的文件，
# 不得由 A 侧修改——已立为跳方请求 X-A-1。在 B 处理它之前，API 入口仍会把
# 超过 50 的请求拦下，而引擎与领域层已经能跑更长的局（场景直载不受影响）。
MAX_TURNS_LIMIT = 1000


__all__ = [
    "COURT_CONSTANTS_V1_STRATEGY",
    "CourtCallBudgetConstants",
    "CourtConstants",
    "CourtDeviationConstants",
    "CourtInsubordinationConstants",
    "CourtPersonnelConstants",
    "CourtPredictionConstants",
    "CourtTrustConstants",
    "EconomyConstants",
    "MAX_TURNS_LIMIT",
    "MilitaryConstants",
    "PoliticsConstants",
    "PeaceConstants",
    "court_constants_v1",
]
