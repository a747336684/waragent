"""合法性判官与错误码表（施工步骤 5 / §11.22 / §11.27）。

硬约束：
- code 为封闭枚举。legal_values 必填（除标注 — 者）。
- LEGAL_ACTIONS 中已裁剪掉的目标仍然合法（§11.22）。
- 本模块不产生任何修复提示文案；文案在 repair.py 与错误码合编。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from app.agents.action_costs import can_afford_fortify, fortify_cost
from app.agents.response_parser import DiplomaticIntent, MainActionIntent, ParsedDecision
from app.domain.commands import DiplomaticCommand, MilitaryCommand, TurnCommandSet
from app.domain.enums import DiplomaticAction, MilitaryAction, ProposalStatus
from app.domain.hexgrid import grid_neighbors
from app.domain.world import WorldState

ATTACK_ACTIONS = {
    MilitaryAction.PROBE,
    MilitaryAction.ASSAULT,
    MilitaryAction.BREAKTHROUGH,
}
FRONT_ACTIONS = {
    MilitaryAction.REINFORCE_FRONT,
    MilitaryAction.RECON,
    MilitaryAction.RAID_SUPPLY,
    MilitaryAction.WITHDRAW,
}
# §8.2 修订：和平期可针对边境地区的前线类动作（前沿部署 / 侦察）。
BORDER_CAPABLE_ACTIONS = {
    MilitaryAction.REINFORCE_FRONT,
    MilitaryAction.RECON,
}
REGION_SELF_ACTIONS = {MilitaryAction.FORTIFY}
NO_TARGET_ACTIONS = {MilitaryAction.MOBILIZE, MilitaryAction.HOLD}

COMMITMENT_RANGES: dict[MilitaryAction, tuple[float, float]] = {
    MilitaryAction.PROBE: (0.10, 0.25),
    MilitaryAction.ASSAULT: (0.20, 0.60),
    MilitaryAction.BREAKTHROUGH: (0.50, 0.80),
}

MAX_ASSESSMENT_CHARS = 120
MAX_PUBLIC_MESSAGE_CHARS = 400
MAX_STRATEGIC_GOAL_CHARS = 400


class ValidationCode(str, Enum):
    NO_DECISION_BLOCK = "NO_DECISION_BLOCK"
    MISSING_FIELD = "MISSING_FIELD"
    UNKNOWN_ACTION = "UNKNOWN_ACTION"
    TARGET_NOT_FOUND = "TARGET_NOT_FOUND"
    TARGET_TYPE_MISMATCH = "TARGET_TYPE_MISMATCH"
    TARGET_NOT_ADJACENT = "TARGET_NOT_ADJACENT"
    TARGET_NOT_AT_WAR = "TARGET_NOT_AT_WAR"
    TARGET_NOT_FORTIFIABLE = "TARGET_NOT_FORTIFIABLE"
    COMMITMENT_OUT_OF_RANGE = "COMMITMENT_OUT_OF_RANGE"
    ACTION_NOT_AVAILABLE = "ACTION_NOT_AVAILABLE"
    INSUFFICIENT_RESOURCES = "INSUFFICIENT_RESOURCES"
    TOO_MANY_DIPLOMATIC_ACTIONS = "TOO_MANY_DIPLOMATIC_ACTIONS"
    DUPLICATE_PROPOSAL = "DUPLICATE_PROPOSAL"
    WAR_GOAL_INVALID = "WAR_GOAL_INVALID"
    PEACE_TERMS_EXCEED_GOALS = "PEACE_TERMS_EXCEED_GOALS"
    MESSAGE_TOO_LONG = "MESSAGE_TOO_LONG"


class ValidationFailure(Exception):
    def __init__(
        self,
        code: ValidationCode,
        legal_values: list,
        original_intent: str,
        message: str = "",
    ):
        self.code = code
        self.legal_values = list(legal_values or [])
        self.original_intent = original_intent or ""
        self.message = message or f"ValidationFailure[{code.value}]"
        super().__init__(self.message)


@dataclass
class ValidationContext:
    world: WorldState
    country_id: str

    def controlled_region_ids(self) -> set:
        return {
            r.id for r in self.world.regions.values()
            if r.controller_country_id == self.country_id
        }

    def enemy_country_ids(self) -> set:
        return self.world.active_war_enemies(self.country_id)

    def region(self, region_id: str):
        return self.world.regions.get(region_id)

    def is_own_front(self, front_id: str) -> bool:
        f = self.world.fronts.get(front_id)
        if f is None:
            return False
        return (
            self.country_id in f.side_a_countries
            or self.country_id in f.side_b_countries
        )

    def other_country_ids(self) -> list:
        # v1.23 收尾（§35.5 第 1 条）：已出局的国家不进合法值列表。
        # 这个列表同时是 TARGET_NOT_FOUND 时回给 AI 的 legal_values，
        # 把已亡国列在里面等于主动引导它下一次接着错。
        return [
            c for c in sorted(self.world.countries.keys())
            if c != self.country_id and self.world.is_country_active(c)
        ]

    def own_front_ids(self) -> list:
        return sorted(f.id for f in self.world.fronts.values() if self.is_own_front(f.id))

    def border_region_ids(self) -> list:
        """本国控制、且与他国控制区接壤的地区（和平期前沿，§8.2 修订）。"""
        out = []
        for r in self.world.regions.values():
            if r.controller_country_id != self.country_id:
                continue
            for nb_id in r.neighbors:
                nb = self.world.regions.get(nb_id)
                if nb and nb.controller_country_id is not None and nb.controller_country_id != self.country_id:
                    out.append(r.id)
                    break
        return sorted(out)


def _declared_war_targets(parsed) -> set:
    """§26.1：本次决策中被 DECLARE_WAR 点名的国家。

    用于允许“宣战 + 同回合进攻”的突袭开局：回合流水线里 DIPLOMACY 先于 COMBAT，
    所以打仗时战争已经建立。
    """
    out = set()
    for d in getattr(parsed, "diplomatic", None) or []:
        if str(getattr(d, "action", "")) == DiplomaticAction.DECLARE_WAR.value and d.target:
            out.add(d.target)
    return out


def _attack_targets(ctx: ValidationContext, parsed=None) -> list:
    controlled = ctx.controlled_region_ids()
    enemies = set(ctx.enemy_country_ids())
    # §26.1：同一决策里宣战的对象，其地区也是合法进攻目标。
    if parsed is not None:
        enemies |= _declared_war_targets(parsed)
    lst = []
    for r in ctx.world.regions.values():
        if r.controller_country_id == ctx.country_id:
            continue
        # Defect-FF：与 _validate_military 的 TARGET_NOT_AT_WAR 判定保持一致，
        # 否则和平期给出的 legal_values 全是必然被拒的目标，白白烧掉修复机会。
        if r.controller_country_id not in enemies:
            continue
        if not any(nb in controlled for nb in r.neighbors):
            continue
        lst.append(r.id)
    lst.sort()
    return lst


def _hex_attack_targets(ctx: ValidationContext, parsed=None) -> list:
    """§27 第 3 步：格层战争时的合法进攻目标格键（q,r）。

    候选 = 敌国（含同决策 DECLARE_WAR 对象）控制、且与本国控制格相邻的格子。
    """
    enemies = set(ctx.enemy_country_ids())
    if parsed is not None:
        enemies |= _declared_war_targets(parsed)
    own = ctx.country_id
    lst = []
    for cell in ctx.world.hex_grid.values():
        if cell.controller_country_id not in enemies:
            continue
        if not any(
            nb.controller_country_id == own
            for nb in grid_neighbors(ctx.world.hex_grid, cell)
        ):
            continue
        lst.append(cell.key)
    lst.sort()
    return lst


def _hex_mode(ctx: ValidationContext) -> bool:
    return bool(getattr(ctx.world, "hex_warfare", False)) and bool(
        getattr(ctx.world, "hex_grid", None)
    )


def _cell_of(ctx: ValidationContext, target):
    """target 是否是一个合法格键 ``q,r``；不是则返回 None。"""
    if not target or not _hex_mode(ctx):
        return None
    return ctx.world.hex_grid.get(target)


def _fortifiable_cell_targets(ctx: ValidationContext) -> list:
    """v1.24：FORTIFY 的格层合法值。工事等级仍然记在 Region 上（§8.6），
    所以这里只把“哪些格可以下令”下放到格，实际生效对象是格所属地区。"""
    out = []
    for cell in ctx.world.hex_grid.values():
        if cell.controller_country_id != ctx.country_id:
            continue
        region = ctx.world.regions.get(cell.region_id)
        if region is None or region.controller_country_id != ctx.country_id:
            continue
        if region.fortification_level >= 4:
            continue
        if not can_afford_fortify(ctx.world, ctx.country_id, region):
            continue
        out.append(cell.key)
    return sorted(out)


def _front_of_cell(ctx: ValidationContext, key: str):
    """把己方前线格翻回它所在的 Front（§27.2 border_cells_a/b 由引擎逐回合刷新）。"""
    for f in sorted(ctx.world.fronts.values(), key=lambda f: f.id):
        if ctx.country_id in f.side_a_countries and key in f.border_cells_a:
            return f.id
        if ctx.country_id in f.side_b_countries and key in f.border_cells_b:
            return f.id
    return None


def _front_cell_targets(ctx: ValidationContext, border_capable: bool) -> list:
    """v1.24：前线类动作的格层合法值 = 己方前线格（+ 和平期本国边境格）。"""
    out = set()
    for f in ctx.world.fronts.values():
        if ctx.country_id in f.side_a_countries:
            out.update(f.border_cells_a)
        elif ctx.country_id in f.side_b_countries:
            out.update(f.border_cells_b)
    if border_capable:
        for cell in ctx.world.hex_grid.values():
            if cell.controller_country_id != ctx.country_id:
                continue
            if any(
                nb.controller_country_id not in (None, ctx.country_id)
                for nb in grid_neighbors(ctx.world.hex_grid, cell)
            ):
                out.add(cell.key)
    return sorted(k for k in out if k in ctx.world.hex_grid)


def _fortifiable_targets(ctx: ValidationContext) -> list:
    lst = [
        r.id for r in ctx.world.regions.values()
        if r.controller_country_id == ctx.country_id
        and r.fortification_level < 4
        and can_afford_fortify(ctx.world, ctx.country_id, r)
    ]
    lst.sort()
    return lst


def _payload_war_goals(content: str) -> list:
    if not content:
        return []
    up = content.upper()
    hits = []
    for goal in ("TAKE_REGION", "DEFEND_ALLY", "REPARATIONS", "REGIME_PRESSURE"):
        if goal in up:
            hits.append(goal)
    return hits


def _strip_target_brackets(target: Optional[str]) -> Optional[str]:
    """v1.35：TARGET 现在要求带括号回填，接收时去掉最外层一层包装括号。只剥一层，
    不处理内层括号（格键本身不含括号）。"""
    if target is None:
        return None
    t = target.strip()
    if len(t) >= 2 and t[0] == "(" and t[-1] == ")":
        return t[1:-1].strip()
    return t


def _validate_military(parsed: ParsedDecision, ctx: ValidationContext) -> MilitaryCommand:
    """向后兼容入口：只验证并返回第 1 个主军事动作槽位。"""
    return _validate_military_all(parsed, ctx)[0]


def _validate_military_all(parsed: ParsedDecision, ctx: ValidationContext) -> list:
    """v1.35：验证本回合的所有主军事动作槽位（1-3 个），按出现顺序返回 MilitaryCommand 列表。"""
    slots = parsed.main_actions
    if len(slots) > 3:
        raise ValidationFailure(
            ValidationCode.MISSING_FIELD,
            legal_values=["MAIN_ACTION", "MAIN_ACTION_2", "MAIN_ACTION_3"],
            original_intent=parsed.block_text[:200],
            message="主军事动作每回合最多 3 个",
        )
    if not slots:
        raise ValidationFailure(
            ValidationCode.MISSING_FIELD,
            legal_values=["MAIN_ACTION"],
            original_intent=parsed.block_text[:200],
        )
    return [_validate_military_slot(slot, parsed, ctx) for slot in slots]


def _validate_military_slot(slot: "MainActionIntent", parsed: ParsedDecision, ctx: ValidationContext) -> MilitaryCommand:
    if not slot.action:
        raise ValidationFailure(
            ValidationCode.MISSING_FIELD,
            legal_values=["MAIN_ACTION"],
            original_intent=parsed.block_text[:200],
        )
    try:
        action = MilitaryAction(slot.action)
    except ValueError:
        raise ValidationFailure(
            ValidationCode.UNKNOWN_ACTION,
            legal_values=[a.value for a in MilitaryAction],
            original_intent=slot.action_raw or slot.action,
        )

    target = _strip_target_brackets(slot.target)
    # v1.35.3：先记下 AI 原本选的目标（去括号后的格坐标）。下面各分支会把 target
    # 翻译成引擎内部的 Front / Region ID，翻译后就拿不回原坐标了。
    original_target = target
    if action in NO_TARGET_ACTIONS:
        target = None
    elif action in ATTACK_ACTIONS:
        if getattr(ctx.world, "hex_warfare", False):
            # §27 第 3 步：格层战争时进攻目标是格子键 q,r（AI 从引擎推荐的
            # ≤3 个关键格中选择）；敌人判定与 §26.1 宣战突袭保持一致。
            enemies = set(ctx.enemy_country_ids())
            declared = _declared_war_targets(parsed)
            # v1.37 修复：合法值与提示词里的坐标写法统一带括号。此前主提示词要求
            # 写 (-2,1)，修复轮却把合法值列成裸 1,-1，等于教模型两套格式。
            legal_hex = [f"({k})" for k in _hex_attack_targets(ctx, parsed)]
            if not target:
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_FOUND,
                    legal_values=legal_hex,
                    original_intent=f"{action.value} / TARGET=None",
                )
            cell = ctx.world.hex_grid.get(target)
            if cell is None:
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_FOUND,
                    legal_values=legal_hex,
                    original_intent=target,
                )
            if cell.controller_country_id not in (enemies | declared):
                # v1.37 修复：格子存在，只是它的归属国本回合没有被宣战。旧实现一律
                # 报 TARGET_NOT_FOUND（“没有这个目标”），模型据此无法改对，第二轮
                # 往往干脆填 TARGET=None 再错一次、整国降级 HOLD。这里说清是谁的格。
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_AT_WAR,
                    legal_values=legal_hex,
                    original_intent=target,
                    message=(
                        f"({target}) 由 {cell.controller_country_id} 控制，"
                        f"本国与 {cell.controller_country_id} 尚未交战；要打这一格，"
                        f"必须在同一决策的外交行里对 {cell.controller_country_id} "
                        "DECLARE_WAR，或改打上面列出的其它格"
                    ),
                )
            if not any(
                nb.controller_country_id == ctx.country_id
                for nb in grid_neighbors(ctx.world.hex_grid, cell)
            ):
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_ADJACENT,
                    legal_values=legal_hex,
                    original_intent=target,
                )
        else:
            if not target:
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_FOUND,
                    legal_values=_attack_targets(ctx, parsed),
                    original_intent=f"{action.value} / TARGET=None",
                )
            # 优先判断 front vs region 类型混淆
            if target in ctx.world.fronts and target not in ctx.world.regions:
                raise ValidationFailure(
                    ValidationCode.TARGET_TYPE_MISMATCH,
                    legal_values=_attack_targets(ctx, parsed),
                    original_intent=target,
                    message=f"{action.value} 需要地区 ID，而非前线 ID",
                )
            region = ctx.region(target)
            if region is None:
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_FOUND,
                    legal_values=_attack_targets(ctx, parsed),
                    original_intent=target,
                )
            enemies = set(ctx.enemy_country_ids())
            # §26.1 突袭：尚未交战的国家，只要本回合同时对它 DECLARE_WAR 就可以打。
            # 这消除了“宣战当回合只能干等、白送对手一回合筑垒”的先手惩罚。
            declared = _declared_war_targets(parsed)
            if region.controller_country_id not in (enemies | declared):
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_AT_WAR,
                    legal_values=sorted(enemies | declared),
                    original_intent=target,
                    message=(
                        "对尚未交战的国家发起进攻时，必须在同一决策的外交动作里对其 DECLARE_WAR"
                    ),
                )
            controlled = ctx.controlled_region_ids()
            if not any(nb in controlled for nb in region.neighbors):
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_ADJACENT,
                    legal_values=_attack_targets(ctx, parsed),
                    original_intent=target,
                )
    elif action in REGION_SELF_ACTIONS:
        # v1.24 全面格层化：FORTIFY 的目标现在是格键。这里把它翻回所属 Region
        # 后复用原有的归属 / 等级 / 费用校验，引擎侧语义完全不变；地区 ID 仍然可用，
        # 旧场景与历史用例向后兼容。
        fort_legal = _fortifiable_cell_targets(ctx) if _hex_mode(ctx) else []
        if not fort_legal:
            fort_legal = _fortifiable_targets(ctx)
        _cell = _cell_of(ctx, target)
        if _cell is not None:
            target = _cell.region_id
        if not target:
            raise ValidationFailure(
                ValidationCode.TARGET_NOT_FOUND,
                legal_values=fort_legal,
                original_intent=f"{action.value} / TARGET=None",
            )
        region = ctx.region(target)
        if region is None or region.controller_country_id != ctx.country_id:
            raise ValidationFailure(
                ValidationCode.TARGET_NOT_FORTIFIABLE,
                legal_values=fort_legal,
                original_intent=target,
            )
        if region.fortification_level >= 4:
            raise ValidationFailure(
                ValidationCode.TARGET_NOT_FORTIFIABLE,
                legal_values=fort_legal,
                original_intent=target,
            )
        # §11.9/11.27：工事费用 = fortify_cost_base × (当前等级 + 1)，国库不足则动作无法执行。
        required_gold = fortify_cost(ctx.world, region)
        own = ctx.world.countries.get(ctx.country_id)
        if own is not None and own.treasury < required_gold:
            raise ValidationFailure(
                ValidationCode.INSUFFICIENT_RESOURCES,
                legal_values=[MilitaryAction.HOLD.value, MilitaryAction.MOBILIZE.value],
                original_intent=f"FORTIFY {target} cost={required_gold}",
                message="国库不足以支付工事费用",
            )
    elif action in FRONT_ACTIONS:
        # §8.2 修订 / §11.22 / §11.27：REINFORCE_FRONT 与 RECON 战时针对本国前线，
        # 和平期亦可针对本国边境地区（前沿部署 / 侦察邻国）；RAID_SUPPLY 与 WITHDRAW 仍仅限前线。
        border_capable = action in BORDER_CAPABLE_ACTIONS
        own_fronts = ctx.own_front_ids()
        borders = ctx.border_region_ids() if border_capable else []
        legal_targets = own_fronts + borders
        # v1.24 全面格层化：REINFORCE_FRONT / RECON / RAID_SUPPLY / WITHDRAW
        # 同样收格键。前线格翻回 Front；和平期的本国边境格翻回所属 Region。
        # 地区层邻接表（Region.neighbors）与格层邻接并不总是一致，因此翻译出来的
        # 前沿地区如果不在 border_region_ids 里，以格层为准补登，否则会把
        # 地图上真实接壤敌国的格判为非法目标。
        hex_legal = _front_cell_targets(ctx, border_capable) if _hex_mode(ctx) else []
        _cell = _cell_of(ctx, target)
        if _cell is not None:
            _fid = _front_of_cell(ctx, _cell.key)
            if _fid is not None:
                target = _fid
            elif border_capable and _cell.controller_country_id == ctx.country_id:
                target = _cell.region_id
                if target in ctx.world.regions and target not in borders:
                    borders = borders + [target]
                    legal_targets = own_fronts + borders
        legal_display = hex_legal or legal_targets
        if not legal_targets:
            raise ValidationFailure(
                ValidationCode.ACTION_NOT_AVAILABLE,
                legal_values=[MilitaryAction.MOBILIZE.value, MilitaryAction.HOLD.value],
                original_intent=action.value,
                message=(
                    f"{action.value} 需要至少一条本国参与的前线或一处边境地区"
                    if border_capable
                    else f"{action.value} 需要至少一条本国参与的前线"
                ),
            )
        if not target:
            raise ValidationFailure(
                ValidationCode.TARGET_NOT_FOUND,
                legal_values=legal_display,
                original_intent=f"{action.value} / TARGET=None",
            )
        is_front = ctx.is_own_front(target)
        is_border = border_capable and target in borders
        if not is_front and not is_border:
            if (
                not border_capable
                and target in ctx.world.regions
                and target not in ctx.world.fronts
            ):
                raise ValidationFailure(
                    ValidationCode.TARGET_TYPE_MISMATCH,
                    legal_values=hex_legal or own_fronts,
                    original_intent=target,
                )
            raise ValidationFailure(
                ValidationCode.TARGET_NOT_FOUND,
                legal_values=legal_display,
                original_intent=target,
            )

    commitment: Optional[float] = slot.commitment
    if action in COMMITMENT_RANGES:
        lo, hi = COMMITMENT_RANGES[action]
        if commitment is None:
            commitment = lo
        elif commitment < lo or commitment > hi:
            raise ValidationFailure(
                ValidationCode.COMMITMENT_OUT_OF_RANGE,
                legal_values=[lo, hi],
                original_intent=f"{action.value} commitment={commitment}",
            )
    elif action is MilitaryAction.MOBILIZE:
        # v1.33：之前此处无条件走 else 分支把 commitment 打回 None，导致 MOBILIZE 无论
        # AI 写什么都被丢弃，引擎永远只用 mobilize_ratio_default，AI 完全无法自主控制
        # 本回合征召多少。现在允许在引擎配置的 [mobilize_ratio_min, mobilize_ratio_max]
        # 区间内自行选择比例；留空时不强制补默认值，交给 mobilization 引擎按
        # mobilize_ratio_default 自行补齐（两处保持单一事实来源，避免重复硬编码）。
        mc = ctx.world.military_constants
        lo, hi = mc.mobilize_ratio_min, mc.mobilize_ratio_max
        if commitment is not None and (commitment < lo or commitment > hi):
            raise ValidationFailure(
                ValidationCode.COMMITMENT_OUT_OF_RANGE,
                legal_values=[lo, hi],
                original_intent=f"{action.value} commitment={commitment}",
            )
    else:
        commitment = None

    return MilitaryCommand(
        action=action,
        target_id=target,
        commitment=commitment,
        target_display=(original_target if target is not None else None),
    )


def _validate_diplomatic(parsed: ParsedDecision, ctx: ValidationContext) -> list:
    # §26.2：DECLARE_WAR 不占用两个外交名额。
    # 旧机制下宣战要和被使用 51 次的 SEND_SECRET_MESSAGE 抢槽，开战的机会成本过高；
    # 宣战是军事决策而非常规外交往来，应当单独计数。
    budgeted = [
        d for d in parsed.diplomatic
        if str(getattr(d, "action", "")) != DiplomaticAction.DECLARE_WAR.value
    ]
    if len(budgeted) > 2:
        raise ValidationFailure(
            ValidationCode.TOO_MANY_DIPLOMATIC_ACTIONS,
            legal_values=[2],
            original_intent=str([d.action for d in parsed.diplomatic]),
        )
    # v1.35.3：同一回合内两条外交动作互相矛盾的拦截。实跑里出现过
    # “ACCEPT_PROPOSAL->draken 与 REJECT_PROPOSAL->draken”同时下达：对同一国又接受又拒绝，
    # 引擎只会按顺序执行到其中一条，另一条静默丢弃，意图变得不可推断。
    # 同理拦截对同一国重复下达完全相同的动作（白占一个外交名额）。
    _CONFLICTING = {
        (DiplomaticAction.ACCEPT_PROPOSAL.value, DiplomaticAction.REJECT_PROPOSAL.value),
        (DiplomaticAction.PROPOSE_ALLIANCE.value, DiplomaticAction.DECLARE_WAR.value),
        (DiplomaticAction.PROPOSE_PEACE.value, DiplomaticAction.DECLARE_WAR.value),
        (DiplomaticAction.PROPOSE_NON_AGGRESSION.value, DiplomaticAction.DECLARE_WAR.value),
    }
    _seen: dict = {}
    for _d in parsed.diplomatic:
        _act = str(getattr(_d, "action", ""))
        _tgt = getattr(_d, "target", None)
        if not _tgt or _act in ("", "NONE"):
            continue
        for _prev in _seen.get(_tgt, []):
            if _prev == _act or (_prev, _act) in _CONFLICTING or (_act, _prev) in _CONFLICTING:
                raise ValidationFailure(
                    ValidationCode.DUPLICATE_PROPOSAL,
                    legal_values=[_prev],
                    original_intent=f"{_prev}->{_tgt} + {_act}->{_tgt}",
                    message="同一回合不能对同一国家下达重复或相互矛盾的外交动作",
                )
        _seen.setdefault(_tgt, []).append(_act)
    out = []
    for d in parsed.diplomatic:
        if d.action == "NONE":
            continue
        try:
            action = DiplomaticAction(d.action)
        except ValueError:
            raise ValidationFailure(
                ValidationCode.UNKNOWN_ACTION,
                legal_values=[a.value for a in DiplomaticAction],
                original_intent=d.raw,
            )
        if action is DiplomaticAction.NONE:
            continue
        target = d.target
        needs_target = action not in {DiplomaticAction.NONE, DiplomaticAction.SEND_PUBLIC_MESSAGE}
        if needs_target:
            if not target:
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_FOUND,
                    legal_values=ctx.other_country_ids(),
                    original_intent=d.raw,
                )
            # v1.23 收尾（§35.5 第 1 条）：已出局的国家与「不存在的国家」同等。
            # 它仍留在 world.countries 里（终局计分要用），所以光靠上面的
            # 存在性检查拦不住，必须单独判一次。
            if (
                target == ctx.country_id
                or target not in ctx.world.countries
                or not ctx.world.is_country_active(target)
            ):
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_FOUND,
                    legal_values=ctx.other_country_ids(),
                    original_intent=target,
                )
        # §11.27：响应一个已终态/不存在的提议，由 validator 兜底为 DUPLICATE_PROPOSAL。
        if action in (DiplomaticAction.ACCEPT_PROPOSAL, DiplomaticAction.REJECT_PROPOSAL):
            pending_senders = sorted({
                pr.sender
                for pr in ctx.world.proposals.values()
                if pr.status is ProposalStatus.PENDING
                and ctx.country_id in pr.recipients
            })
            if target not in pending_senders:
                raise ValidationFailure(
                    ValidationCode.DUPLICATE_PROPOSAL,
                    legal_values=pending_senders,
                    original_intent=d.raw,
                    message="没有来自该国的待响应提议",
                )
        # 引擎的消息动作读取 payload["text"]；这里同时写入 text，避免真实
        # 「LLM→校验→执行」链路里公开/密信正文恒空（单测因手写引擎形状 payload 而漏检）。
        payload = {"content": d.content, "text": d.content}
        if action in (DiplomaticAction.ACCEPT_PROPOSAL, DiplomaticAction.REJECT_PROPOSAL):
            # 将发起国解析为具体 proposal_id（选该国最早的待响应提议），
            # 否则引擎 _do_accept/_do_reject 拿不到 proposal_id 会静默丢弃。
            cand = sorted(
                (
                    pr
                    for pr in ctx.world.proposals.values()
                    if pr.status is ProposalStatus.PENDING
                    and ctx.country_id in pr.recipients
                    and pr.sender == target
                ),
                key=lambda pr: (pr.created_turn, pr.id),
            )
            if cand:
                payload["proposal_id"] = cand[0].id
                # v1.37 修复：同一发起国同回合可能有多条待响应提议。提示词只让模型
                # 填发起国 ID，旧实现只解析出最早一条，其余无法回应。把该国全部
                # 待响应提议一并交给引擎，一次动作回应全部。
                payload["proposal_ids"] = [pr.id for pr in cand]
        if action is DiplomaticAction.DECLARE_WAR:
            goals = _payload_war_goals(d.content)
            if not goals or len(goals) > 2:
                raise ValidationFailure(
                    ValidationCode.WAR_GOAL_INVALID,
                    legal_values=["TAKE_REGION", "DEFEND_ALLY", "REPARATIONS", "REGIME_PRESSURE"],
                    original_intent=d.raw,
                )
            payload["war_goals"] = goals
            # 引擎宣战需要开战理由文本；LLM 把理由写在「内容」段，与战争目标关键词并列。
            payload["casus_belli"] = d.content
        if action is DiplomaticAction.BREAK_TREATY:
            # LLM 只给出毁约对象国家；把它解析为本国与该国之间的一份生效条约 ID，
            # 否则引擎 _do_break_treaty 找不到 agreement_id 会静默丢弃（毁约永不生效）。
            active_ags = sorted(
                (
                    ag
                    for ag in ctx.world.agreements.values()
                    if ag.active
                    and ctx.country_id in ag.parties
                    and target in ag.parties
                ),
                key=lambda ag: (ag.start_turn, ag.id),
            )
            if not active_ags:
                partners = sorted({
                    p
                    for ag in ctx.world.agreements.values()
                    if ag.active and ctx.country_id in ag.parties
                    for p in ag.parties
                    if p != ctx.country_id
                })
                raise ValidationFailure(
                    ValidationCode.TARGET_NOT_FOUND,
                    legal_values=partners,
                    original_intent=d.raw,
                    message="没有与该国生效的条约可供撕毁",
                )
            payload["agreement_id"] = active_ags[0].id
        out.append(
            DiplomaticCommand(action=action, target_country_id=target, payload=payload)
        )
    return out


def validate(
    parsed: ParsedDecision,
    *,
    world: WorldState,
    country_id: str,
    turn: int,
    source_agent_call_id: str,
) -> TurnCommandSet:
    if country_id not in world.countries:
        raise ValidationFailure(
            ValidationCode.TARGET_NOT_FOUND,
            legal_values=sorted(world.countries.keys()),
            original_intent=country_id,
        )
    ctx = ValidationContext(world=world, country_id=country_id)

    if len(parsed.assessment) > MAX_ASSESSMENT_CHARS:
        raise ValidationFailure(
            ValidationCode.MESSAGE_TOO_LONG,
            legal_values=[MAX_ASSESSMENT_CHARS],
            original_intent="ASSESSMENT",
        )
    if parsed.public_message and len(parsed.public_message) > MAX_PUBLIC_MESSAGE_CHARS:
        raise ValidationFailure(
            ValidationCode.MESSAGE_TOO_LONG,
            legal_values=[MAX_PUBLIC_MESSAGE_CHARS],
            original_intent="PUBLIC_MESSAGE",
        )

    military = _validate_military_all(parsed, ctx)
    diplomatic = _validate_diplomatic(parsed, ctx)

    return TurnCommandSet(
        turn=turn,
        country_id=country_id,
        assessment=parsed.assessment[:MAX_ASSESSMENT_CHARS],
        strategic_goal=parsed.strategic_goal[:MAX_STRATEGIC_GOAL_CHARS],
        military=military,
        diplomatic=diplomatic,
        public_message=parsed.public_message,
        degraded=False,
        source_agent_call_id=source_agent_call_id,
    )


def hold_downgrade(*, turn: int, country_id: str, source_agent_call_id: str) -> TurnCommandSet:
    """HOLD 降级（§3.5 / §6 表）：外交为空、degraded=True。"""
    return TurnCommandSet(
        turn=turn,
        country_id=country_id,
        assessment="[HOLD downgrade]",
        strategic_goal="维持阵地",
        military=[MilitaryCommand(action=MilitaryAction.HOLD)],
        diplomatic=[],
        public_message=None,
        degraded=True,
        source_agent_call_id=source_agent_call_id,
    )


__all__ = [
    "ATTACK_ACTIONS",
    "COMMITMENT_RANGES",
    "FRONT_ACTIONS",
    "MAX_ASSESSMENT_CHARS",
    "MAX_PUBLIC_MESSAGE_CHARS",
    "NO_TARGET_ACTIONS",
    "REGION_SELF_ACTIONS",
    "ValidationCode",
    "ValidationContext",
    "ValidationFailure",
    "hold_downgrade",
    "validate",
]
