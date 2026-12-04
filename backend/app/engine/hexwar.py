"""HEX 层逐格战斗（§27 第 3 步，v1.3 升级）。

仅在场景开启 ``hex_warfare: true`` 时由回合编排器接管 COMBAT 阶段；
默认场景（False）完全走既有 ``engine.combat``，逐字节行为不变。

设计要点：
- 战斗在**格子层**结算：进攻方从**与目标格相邻的本国格驻军**中抽取投入，
  胜方进驻被夺格；战斗结果只翻转**单个格子**的控制权，不再一次改变整个 Region。
- 守恒：任何时刻 ``Σ HexCell.garrison == manpower_mobilized`` 近似成立——
  驻军只是已动员兵力的空间分布，战斗只搬运与消耗，不造兵。
- 确定性：子种子 = SHA256(sim_seed|turn|cell_key|salt)，与 combat 的 _mix_seed 同族。
- 政治兼容：事件镜像 ``war.battle_resolved`` 的 numeric_impact 键，
  politics 的疲劳/谈判压力计算无需感知格层。
"""
from __future__ import annotations

import hashlib
import math
import uuid
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from app.domain.commands import TurnCommandSet
from app.domain.execution import ExecutionContext
from app.domain.enums import (
    BattleOutcome, EventDomain, MilitaryAction, RegionControlStatus, Terrain,
    TurnPhase, WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.hexgrid import HexCell, distribute_troops, grid_neighbors, hex_key
from app.domain.modifiers import (
    ModifierKind, ModifierScope, resolve_for_world, turn_modifiers,
)
from app.domain.models import Battle, BattleInputs, War
from app.domain.world import WorldState
from app.engine.economy import _apply_front_morale_penalty
from app.engine.combat import _outcome_label

# ------------------------------------------------------- 因子表（与 §8.6–8.8 同源）
_HEX_OP_FACTOR = {
    MilitaryAction.PROBE: 0.90,
    MilitaryAction.ASSAULT: 1.00,
    MilitaryAction.BREAKTHROUGH: 1.15,
}
_HEX_TERRAIN_DEFENSE = {
    Terrain.PLAINS: 1.00,
    Terrain.FOREST: 1.12,
    Terrain.HILLS: 1.12,
    Terrain.MOUNTAINS: 1.30,
    Terrain.URBAN: 1.22,
    Terrain.COASTAL: 1.00,
}
_HEX_DEFAULT_COMMITMENT = {
    MilitaryAction.PROBE: 0.25,
    MilitaryAction.ASSAULT: 0.40,
    MilitaryAction.BREAKTHROUGH: 0.60,
}
# v1.23 收尾（修复项 2）：战斗宽度。§34.1 的两极化并非出在系数上——实测
# 在“投入兵力 == 守军”的真实平局下，power_ratio 中位数 0.88，本就落在
# 目标区间内。真正失控的是投送量：攻方从深度 2 内的所有格抽兵（实测均
# 4 个源格）砌向单一六角格，而守方只有该格自己的驻军：投送充足时
# ratio 中位数 2.05（DECISIVE 62%），投送单薄时中位数 0.51（DISASTER 58%），
# 中间档两头落空。一个六角格的接战面是有限的，傅兵堆上去也展开不了；
# 反过来，一次真正的强攻也不会只派几百人去送死。因此把实际投入夹到
# 以守军为尺度的区间内（按作战烈度分档），多余部队留在原格不被抽走。
# 低于这个驻军规模的格子算「薄弱占领」：没有成建制的防线，也就不存在
# 战斗宽度约束，攻方可以直接漫过去。不设这个下限的话，上界会把
# 「2000 人打 1 个守兵」也压成兵力平局的硬币，显然荒谬。
_HEX_MIN_COMBAT_WIDTH = 120
# v1.33：作战节奏偏慢的复盘（见交付说明）——原区间把 PROBE/ASSAULT 的实际投入
# 压得太接近守军规模，导致同等兵力互攻时大量结果落在 STALEMATE/ATTACK_FAILED，
# 需要连打很多回合才可能换一次地。适度抬高上限，让愿意多投入的一方能换来
# 更明显的兵力优势，同时不改变下限（不会让保守打法变得更容易）。
_HEX_ENGAGEMENT_BAND = {
    MilitaryAction.PROBE: (0.45, 0.95),
    MilitaryAction.ASSAULT: (0.70, 1.45),
    MilitaryAction.BREAKTHROUGH: (0.95, 1.70),
}
_HEX_CASUALTY = {
    MilitaryAction.PROBE: (0.030, 0.015, 0.045),
    MilitaryAction.ASSAULT: (0.075, 0.045, 0.110),
    MilitaryAction.BREAKTHROUGH: (0.125, 0.080, 0.170),
}


def _cell_seed(sim_seed: int, turn: int, cell_key: str, salt: int = 0) -> int:
    src = f"{sim_seed}|{turn}|{cell_key}|{salt}".encode()
    return int.from_bytes(hashlib.sha256(src).digest()[:8], "big", signed=False)


def _uniform(seed: int, lo: float, hi: float, salt: int = 0) -> float:
    src = f"{seed}|{salt}".encode()
    v = int.from_bytes(hashlib.sha256(src).digest()[:8], "big", signed=False)
    return lo + (hi - lo) * (v / float(2 ** 64))


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _civ_modifier_factor(
    world: WorldState,
    kind: ModifierKind,
    scope_chain: list[tuple[ModifierScope, str]],
    *,
    base: float = 1.0,
    turn: int | None = None,
) -> float:
    """解析既有输入/输出的文明层值；兼容局严格返回传入 ``base``。"""
    ruleset_id = str(getattr(world, "ruleset_id", "") or "")
    if not ruleset_id:
        return float(base)
    from app.domain.civ import _try_load_ruleset

    ruleset = _try_load_ruleset(ruleset_id)
    if ruleset is None:
        return float(base)
    resolved_turn = (
        int(getattr(getattr(world, "simulation", None), "current_turn", 0) or 0)
        if turn is None
        else int(turn)
    )
    return float(
        resolve_for_world(
            world,
            resolved_turn,
            float(base),
            kind,
            scope_chain,
            turn_modifiers(world, resolved_turn),
            ruleset,
        ).value
    )


# ------------------------------------------------------- 战争关系查询

def war_enemy_country_ids(world: WorldState, country_id: str) -> set[str]:
    """与本国处于 ACTIVE 战争的对方国家集合。"""
    out: set[str] = set()
    for war in world.wars.values():
        if war.status is not WarStatus.ACTIVE:
            continue
        if country_id in war.attackers:
            out.update(war.defenders)
        elif country_id in war.defenders:
            out.update(war.attackers)
    return out


def world_at_war(world: WorldState, a: str, b: str) -> bool:
    return b in war_enemy_country_ids(world, a)


def _war_id_between(world: WorldState, a: str, b: str) -> str | None:
    for war in world.wars.values():
        if war.status is not WarStatus.ACTIVE:
            continue
        sides = set(war.attackers) | set(war.defenders)
        if a in sides and b in sides and (
            (a in war.attackers) != (b in war.attackers)
        ):
            return war.id
    return None


def _front_id_between(world: WorldState, a: str, b: str) -> str | None:
    for front in world.fronts.values():
        sides = set(front.side_a_countries) | set(front.side_b_countries)
        if a in sides and b in sides and (
            (a in front.side_a_countries) != (b in front.side_a_countries)
        ):
            return front.id
    return None


# ------------------------------------------------------- 第 4 步：格层边境自动生成 + 前线长度
# 每条边境格对应的补给基准需求，以 logistics_troop_unit 为尺度（与 combat.py §11.9 同源）。
_HEX_SUPPLY_PER_CELL_FACTOR = 0.15


def hex_border_cells(world: WorldState, front) -> tuple[list[str], list[str]]:
    """按**当前格子控制权**（而非 Region 归属）重算 front 双方的接触格。

    与 mobilization._ensure_fronts 的 Region 级自动生成同构，但粒度下沉到格子，
    因此能反映第 3 步逐格战斗造成的控制权变化。返回 (border_cells_a, border_cells_b)。
    """
    grid = world.hex_grid
    if not grid:
        return [], []
    side_a = set(front.side_a_countries)
    side_b = set(front.side_b_countries)
    border_a: set[str] = set()
    border_b: set[str] = set()
    for cell in grid.values():
        cc = cell.controller_country_id
        if cc is None:
            continue
        if cc in side_a:
            if any(nb.controller_country_id in side_b for nb in grid_neighbors(grid, cell)):
                border_a.add(cell.key)
        elif cc in side_b:
            if any(nb.controller_country_id in side_a for nb in grid_neighbors(grid, cell)):
                border_b.add(cell.key)
    return sorted(border_a), sorted(border_b)


def sync_hex_front_borders(world: WorldState) -> None:
    """逐回合刷新所有 ACTIVE 战争前线的格层边境（"边境格自动形成前线"）。

    只写 border_cells_a/b，不触碰 Region 的 border_regions_a/b 及前线的
    创建/解散判定——那仍由 mobilization._ensure_fronts 负责，本函数只是
    在其基础上补充格层视图，供本模块的补给/兵力计算使用。
    """
    if not world.hex_grid:
        return
    for front in world.fronts.values():
        war = world.wars.get(front.war_id)
        if war is None or war.status is not WarStatus.ACTIVE:
            continue
        border_a, border_b = hex_border_cells(world, front)
        front.border_cells_a = border_a
        front.border_cells_b = border_b


def country_border_cell_count(world: WorldState, country_id: str, front) -> int:
    """本国在该前线上实际接触敌境的格子数——"前线长度"的国别分摊。

    只统计 country_id 自己控制、且与对方阵营格子相邻的格子，因此同一阵营
    多国分摊各自的实际接触长度，而不是整条前线平均分配。
    """
    grid = world.hex_grid
    if not grid:
        return 0
    if country_id in front.side_a_countries:
        enemies = set(front.side_b_countries)
    elif country_id in front.side_b_countries:
        enemies = set(front.side_a_countries)
    else:
        return 0
    if not enemies:
        return 0
    count = 0
    for cell in grid.values():
        if cell.controller_country_id != country_id:
            continue
        if any(nb.controller_country_id in enemies for nb in grid_neighbors(grid, cell)):
            count += 1
    return count


def front_length(world: WorldState, front) -> int:
    """前线总长度 = 双方接触格数之和（用于展示/诊断；供给计算用国别分摊版本）。"""
    border_a, border_b = hex_border_cells(world, front)
    return len(border_a) + len(border_b)


def hex_front_supply_ratio(
    world: WorldState,
    front,
    country_id: str,
    *,
    op_mult: float = 1.0,
    turn: int | None = None,
) -> float:
    """前线长度决定的补给比率，与 combat.py §11.9/§8.5 同构公式：
    ratio = clamp(supply_capacity / supply_demand, 0.25, 1.10)。

    supply_demand 以本国在该前线的接触格数（country_border_cell_count）为基数，
    而非 deployed 兵力——前线越长，同等驻军下补给压力越大。
    """
    country = world.countries.get(country_id)
    if country is None:
        return 1.0
    length = country_border_cell_count(world, country_id, front)
    if length <= 0:
        return 1.10
    mc = world.military_constants
    supply_demand = length * mc.logistics_troop_unit * _HEX_SUPPLY_PER_CELL_FACTOR * op_mult
    # G-3 / §2.4：只改既有输入。国家所控道路的 CELL 修正与 WORLD/COUNTRY
    # 修正一起汇入一个 SUPPLY_RANGE 因子；需求式、连通算法与 0.25..1.10
    # 夹取区间一个字不动。
    scopes: list[tuple[ModifierScope, str]] = [
        (ModifierScope.WORLD, ""),
        (ModifierScope.COUNTRY, country_id),
    ]
    scopes.extend(
        (ModifierScope.CELL, key)
        for key, cell in sorted((getattr(world, "hex_grid", None) or {}).items())
        if cell.controller_country_id == country_id
    )
    supply_factor = _civ_modifier_factor(
        world,
        ModifierKind.SUPPLY_RANGE,
        scopes,
        turn=turn,
    )
    supply_capacity = (
        country.logistics_capacity * supply_factor * mc.logistics_troop_unit
    )
    return _clamp(supply_capacity / max(supply_demand, 1e-9), 0.25, 1.10)


# ------------------------------------------------------- 第 5 步：补给线（连通性 -> 断补惩罚）
# 完全断补时攻/防战力的下限系数（与前线补给系数 0.50 量级一致，略缓和：
# 补给线是拓扑意义上的“连不连得上”，前线补给比率是数量意义上的“够不够”，
# 两者独立叠乘，因此单项系数不宜过狠，否则双重惩罚会失真）。
# v1.23 收尾（§34.5 遗留）：格层防守此前只享有地形加成，缺少 Region 路径本就有的
# 工事与姿态两项（combat.py：fort = 1.00 + 0.10 * level，上限 +0.40）。
# 缺这两项让守方被系统性低估，是 §34.1「战斗判定两极化」的残余成因之一。
_HEX_FORT_PER_LEVEL = 0.10
_HEX_FORT_MAX_BONUS = 0.40


def hex_fortification_factor(
    world: WorldState, cell: HexCell, *, turn: int | None = None
) -> float:
    """目标格的工事系数。

    格子本身不携带 fortification（§27.1 刻意不把要塞下沉到格层），
    因此沿用所属 Region 的 ``fortification_level``：同一 Region 内的格子
    共享该区的要塞体系。与 §8.6 同口径——每级 +0.10，最多 +0.40。
    """
    region = world.regions.get(cell.region_id)
    if region is None:
        return 1.00
    level = int(getattr(region, "fortification_level", 0) or 0)
    # G-3 / §2.4：保留原公式，只在返回前乘 FORTIFICATION 修正并由规则包
    # clamp。FORTRESS 是 CELL scope；其余来源仍可走 WORLD/COUNTRY/REGION。
    base = 1.00 + min(_HEX_FORT_MAX_BONUS, _HEX_FORT_PER_LEVEL * level)
    scopes = [(ModifierScope.WORLD, "")]
    if cell.controller_country_id:
        scopes.append((ModifierScope.COUNTRY, cell.controller_country_id))
    scopes.extend(
        [
            (ModifierScope.REGION, cell.region_id),
            (ModifierScope.CELL, hex_key(cell.q, cell.r)),
        ]
    )
    return _civ_modifier_factor(
        world,
        ModifierKind.FORTIFICATION,
        scopes,
        base=base,
        turn=turn,
    )


def hex_posture_factor(action: MilitaryAction | None) -> tuple[float, str]:
    """守方姿态系数。与 ``combat._posture_factor`` 完全同值，独立实现以免
    engine 内部互相依赖私有函数（combat.py 与 hexwar.py 是两条并行路径）。
    """
    if action is MilitaryAction.HOLD:
        return 1.08, "HOLD 防御姿态"
    if action in (
        MilitaryAction.PROBE,
        MilitaryAction.ASSAULT,
        MilitaryAction.BREAKTHROUGH,
    ):
        return 0.95, "防守方同时在进攻，防线松动"
    if action is MilitaryAction.WITHDRAW:
        return 0.85, "防守方主动撤退"
    return 1.00, "常规部署"


_HEX_SUPPLY_LINE_MIN_FACTOR = 0.60
# 每回合、每个仍处于战争状态且存在断补控制格的国家，士气衰减量
# （与 economy.py §11.10 步 4 的 0.05×shortfall_ratio 同量级，但断补是持续性拓扑
# 状态而非一次性经济缺口，所以取更小的常数，避免一次围城就迅速崩溃）。
_HEX_SUPPLY_LINE_MORALE_PENALTY = 0.02


# ------------------------------------------------------- 第 6 步：占领进度（格层驱动 Region 控制权）
# 施工文档 §27.6：Region.controller_country_id 不再是权威数据，而是由 HexCell 的
# 实际控制分布反推出的衍生结果——方向与第 3 步之前的 sync_hex_control_from_regions
# 正好相反。
# 首府格是该地区的象征性据点：一旦被他国控制，无论其余格子归属如何，立即整区易手。
_REGION_CONTROL_CAPITAL_RULE = True
# 非首府场景下，某国控制该区 >= 70% 的格子即视为占领进度走完，控制权转移。
_REGION_CONTROL_TRANSFER_RATIO = 0.70
# 某国控制该区 >= 50%（但未达 70%）即标记为 CONTESTED（“过半进入争夺中”），
# 提示玩家/AI 该区正在被蚕食，但控制权尚未真正转移。
_REGION_CONTROL_CONTESTED_RATIO = 0.50


def region_hex_control_counts(world: WorldState, region_id: str) -> dict[str, int]:
    """该地区所有格子的「谁控制了几格」计数（跳过尚无控制方的格子）。"""
    counts: dict[str, int] = {}
    for cell in world.region_hexes(region_id):
        if cell.controller_country_id is None:
            continue
        counts[cell.controller_country_id] = counts.get(cell.controller_country_id, 0) + 1
    return counts


def region_capital_controller(world: WorldState, region_id: str) -> str | None:
    """该地区首府格当前的控制国；地区若无首府格（旧场景无格数据）返回 None。"""
    for cell in world.region_hexes(region_id):
        if cell.is_region_capital:
            return cell.controller_country_id
    return None


def sync_region_control_from_hexes(
    world: WorldState, turn: int, seq_start: int = 0,
) -> tuple[list[DomainEvent], int]:
    """§27 第 6 步：用格层的实际控制分布反推 Region.controller_country_id。

    判定顺序（每地区独立判定，只读写该地区自身字段）：
      1. 若某国格数占比达到 ``_REGION_CONTROL_TRANSFER_RATIO``（默认 70%）
         -> 由该国控制。压倒性优势能盖过首府格（抱着孤城不算控制地区）。
      2. 否则由首府格的控制国控制整区（破城即破国，哪怕它格数不占多）。
      3. 定下控制国后，若其他国家里有人达到
         ``_REGION_CONTROL_CONTESTED_RATIO``（默认 50%）-> 标记 CONTESTED。
      4. 否则状态回落为 NORMAL（controller == owner）或维持 OCCUPIED
         （controller != owner）。

    判定只看当前格分布，不看现任控制国（纯函数），因此同一分布下反复
    同步结果恒定，不会出现逐回合来回抢区的振荡。

    控制权转移时 occupation_turns 清零、control_status 相应改写，与
    combat.py 里 Region 层转移的既有语义保持一致，使 occupation.py 的
    驻军成本/抵抗判定无需感知格层的存在即可继续生效。

    地区若没有格数据（``region_hexes`` 为空，例如未启用六边形的旧存档），
    直接跳过，保证零行为变化。
    """
    events: list[DomainEvent] = []
    seq = seq_start
    if not world.hex_grid:
        return events, seq

    for rid in sorted(world.regions.keys()):
        region = world.regions[rid]
        cells = world.region_hexes(rid)
        if not cells:
            continue
        counts = region_hex_control_counts(world, rid)
        total = sum(counts.values())
        if total == 0:
            continue

        current = region.controller_country_id or region.owner_country_id
        new_controller = current
        reason: str | None = None

        # 判定写成“当前格分布的纯函数”，不参考现任控制国，否则两条规则会互相
        # 拉扯，造成控制权逐回合振荡（守方抱住首府格就能把已失陷的区每回合抢回）。
        top_cid, top_count = max(
            counts.items(), key=lambda kv: (kv[1], kv[0]),
        )
        capital_ctrl = (
            region_capital_controller(world, rid)
            if _REGION_CONTROL_CAPITAL_RULE else None
        )
        if top_count / total >= _REGION_CONTROL_TRANSFER_RATIO:
            new_controller = top_cid
            reason = "hex_majority_70"
        elif capital_ctrl is not None:
            new_controller = capital_ctrl
            reason = "capital_hex_captured"

        if new_controller != current:
            region.controller_country_id = new_controller
            region.occupation_turns = 0
            events.append(_mk_hex_event(
                world, turn, seq, type="war.region_control_transferred",
                actor=[new_controller], subject=[rid],
                desc=(
                    f"{rid} 控制权由 {current} 转移至 {new_controller}"
                    f"（{reason}，格分布 {dict(sorted(counts.items()))}/{total}）"
                ),
                numeric={
                    "region_id": rid, "old_controller": current,
                    "new_controller": new_controller, "reason": reason,
                    "hex_counts": dict(counts), "total_hexes": total,
                    "owner_country_id": region.owner_country_id,
                }))
            seq += 1

        # 状态写回对“刚转手”和“未转手”统一口径，同样只看当前格分布。
        other_max_ratio = max(
            (cnt / total for cid, cnt in counts.items() if cid != new_controller),
            default=0.0,
        )
        if other_max_ratio >= _REGION_CONTROL_CONTESTED_RATIO:
            region.control_status = RegionControlStatus.CONTESTED
        elif new_controller == region.owner_country_id:
            region.control_status = RegionControlStatus.NORMAL
        else:
            region.control_status = RegionControlStatus.OCCUPIED

    return events, seq


def hex_supply_line_cut_cells(world: WorldState, country_id: str) -> set[str]:
    """本国被断补的控制格集合——未能经连续友方格连回首都的格子。

    首都本身已丢失时，``supplied_hexes`` 返回空集，本函数因此会把本国
    全部控制格都判定为断补，这是符合直觉的极端情况（群龙无首）。
    """
    controlled = {c.key for c in world.controlled_hexes(country_id)}
    if not controlled:
        return set()
    supplied = world.supplied_hexes(country_id)
    return controlled - supplied


def sync_hex_supply_lines(world: WorldState) -> None:
    """逐回合刷新 ``HexCell.supplied``（补给线连通性）。

    实际计算委托给 ``WorldState.sync_hex_supply_state``；这里只是把入口摆在
    与 ``sync_hex_front_borders`` 同一处，方便 ``apply_hex_combat`` 统一调用。
    """
    world.sync_hex_supply_state()


def _attacker_supply_line_ratio(
    grid: dict[str, HexCell], own_sources: list[str]
) -> float:
    """投入来源格中「补给畅通」格所占的驻军权重比例，用于攻击力折算。

    按驻军量加权而非按格数加权：一个大驻军的畅通格应该比几个小驻军的断补格
    更能代表这次进攻的补给状况。没有可用驻军时返回 1.0（不额外惩罚，
    因为 ``resolve_cell_battle`` 会在 ``committed <= 0`` 时直接放弃这次进攻）。
    """
    total = sum(grid[k].garrison for k in own_sources if k in grid)
    if total <= 0:
        return 1.0
    supplied = sum(
        grid[k].garrison for k in own_sources if k in grid and grid[k].supplied
    )
    return supplied / total


# ------------------------------------------------------- 目标推荐与驻军写回

@dataclass
class HexTarget:
    """引擎推荐给 AI 的关键目标格（最多 3 个）。"""

    key: str
    q: int
    r: int
    region_id: str
    terrain: str
    controller_country_id: str
    garrison: int
    is_region_capital: bool


def recommend_targets(
    world: WorldState,
    country_id: str,
    *,
    max_targets: int = 3,
    extra_enemy_country_ids: set[str] | None = None,
) -> list[HexTarget]:
    """为 AI 推荐最多 ``max_targets`` 个关键目标格。

    候选 = 敌国控制、且与本国控制格相邻的格子。
    排序：首府格优先 > 驻军弱优先（软目标）> 键名字典序（确定性）。
    """
    enemies = war_enemy_country_ids(world, country_id)
    if extra_enemy_country_ids:
        enemies = set(enemies) | set(extra_enemy_country_ids)
        enemies.discard(country_id)
    # v1.23 收尾（§35.5 第 1 条）：已出局的国家不再作为推荐进攻对象。
    # 正常情况下它也早已没有控制格，但「宣战即开打」的 extra_enemy
    # 路径可能把它重新塞回来，这里统一拦住。
    enemies = {e for e in enemies if world.is_country_active(e)}
    if not enemies or not world.hex_grid:
        return []
    own_keys = {c.key for c in world.hex_grid.values()
                if c.controller_country_id == country_id}
    out: list[HexTarget] = []
    for cell in world.hex_grid.values():
        holder = cell.controller_country_id
        if holder is None or holder not in enemies:
            continue
        if not any(nb.key in own_keys for nb in grid_neighbors(world.hex_grid, cell)):
            continue
        out.append(HexTarget(
            key=cell.key, q=cell.q, r=cell.r,
            region_id=cell.region_id,
            terrain=cell.terrain.value,
            controller_country_id=holder,
            garrison=cell.garrison,
            is_region_capital=cell.is_region_capital,
        ))
    out.sort(key=lambda t: (not t.is_region_capital, t.garrison, t.key))
    return out[:max_targets]


def _reconcile_troop_ledger(world: WorldState) -> None:
    """把前线部署与地区驻军压回 manpower_mobilized 总盘子以内。

    格层战斗的伤亡只扣 manpower_mobilized，不会去动 front.deployment。
    若不对账，几回合后子集之和会超过总盘子，投影出比实际还活着的
    兵更多的驻军——等于阵亡者在前线复活。这里按比例确定性缩减，
    保证 deployed + garrisoned <= mobilized。
    """
    for cid in sorted(world.countries.keys()):
        country = world.countries[cid]
        total = int(country.manpower_mobilized)
        fronts = [f for f in world.fronts.values()
                  if f.deployment_by_country.get(cid, 0) > 0]
        regions = [r for r in world.regions.values()
                   if r.controller_country_id == cid and r.garrison > 0]
        deployed = sum(f.deployment_by_country.get(cid, 0) for f in fronts)
        garrisoned = sum(r.garrison for r in regions)
        subtotal = deployed + garrisoned
        if subtotal <= total:
            continue
        scale = total / subtotal if subtotal > 0 else 0.0
        for f in sorted(fronts, key=lambda x: x.id):
            f.deployment_by_country[cid] = int(
                f.deployment_by_country.get(cid, 0) * scale)
        for r in sorted(regions, key=lambda x: x.id):
            r.garrison = int(r.garrison * scale)


def sync_hex_garrisons_from_ledger(world: WorldState) -> None:
    """把国家账本（mobilized 池 / region.garrison / front 部署）投影到格子驻军。

    写回 ``HexCell.garrison``——第 3 步起格子驻军成为权威数据源。
    与第 2 步的只读投影共用同一摊派规则（``hex_garrison_projection``），
    守恒性由该函数保证：Σ garrison == manpower_mobilized。
    """
    if not world.hex_grid:
        return
    _reconcile_troop_ledger(world)
    for cell in world.hex_grid.values():
        cell.garrison = 0
    for cid in sorted(world.countries.keys()):
        proj = world.hex_garrison_projection(cid)
        for key, value in proj.items():
            cell = world.hex_grid.get(key)
            if cell is not None and cell.controller_country_id == cid:
                cell.garrison = value


# ------------------------------------------------------- 逐格战斗结算

@dataclass
class CellBattleReport:
    """一次逐格战斗的完整中间量（事件与 Battle 记录的数据源）。"""

    target_key: str
    region_id: str
    attacker_id: str
    defender_id: str
    action: MilitaryAction
    committed: int
    garrison_before: int
    attack_power: float
    defense_power: float
    power_ratio: float
    # v1.23 收尾（§34.5）：把守方三项防御乘子显式记入报告。
    terrain_factor: float
    fortification_factor: float
    posture_factor: float
    posture_factor_reason: str
    combat_score: float
    seeded_random: float
    rng_seed: int
    outcome: BattleOutcome
    attacker_losses: int
    defender_losses: int
    defender_routed: int
    control_changed: bool
    retreat_to: dict[str, int] = field(default_factory=dict)


# v1.37 修复：战斗宽度的“软边界”系数（详见 resolve_cell_battle 内注释）。
# 超出上限的兵力按 0.30 递减计入，不足下限时只自动补上一半差额。
_HEX_OVERWIDTH_RETURN = 0.30
_HEX_UNDERWIDTH_FILL = 0.50


def resolve_cell_battle(
    world: WorldState,
    *,
    attacker_id: str,
    from_cells: list[str],
    target_key: str,
    action: MilitaryAction,
    commitment: float,
    turn: int,
    war_id: str | None,
    attacker_supply: float = 1.0,
    defender_supply: float = 1.0,
    attacker_supply_line_ratio: float = 1.0,
    defender_supply_line_cut: bool = False,
    defender_action: MilitaryAction | None = None,
) -> CellBattleReport | None:
    """在格子层结算一次进攻。返回完整报告；目标无效或无兵可投时返回 None。

    本函数直接改动世界状态（格子驻军/控制权、国库兵力、战争伤亡）。
    守恒不变量：Σ garrison 的减少量 == 双方 mobilized 的减少量之和。
    """
    grid = world.hex_grid
    cell = grid.get(target_key)
    if cell is None:
        return None
    defender_id = cell.controller_country_id
    if defender_id is None or defender_id == attacker_id:
        return None
    attacker = world.countries.get(attacker_id)
    defender = world.countries.get(defender_id)
    if attacker is None or defender is None:
        return None

    # 1) 投入：从相邻本国格驻军按承诺比例抽取
    own_sources = [
        k for k in from_cells
        if grid.get(k) is not None and grid[k].controller_country_id == attacker_id
    ]
    available = sum(grid[k].garrison for k in own_sources)
    committed = int(available * commitment)
    # v1.23 收尾（修复项 2）：按战斗宽度重新标定可投送兵力。
    # 上界防止后方预备队无限砌向一个格（DECISIVE 洪水），
    # 下界防止兵力不足时仍硬冲（DISASTER 洪水）——兵不够就多抽一点，
    # 抽不出来则按实际可用量打（available 始终是硬上限）。
    band_lo, band_hi = _HEX_ENGAGEMENT_BAND[action]
    if cell.garrison >= _HEX_MIN_COMBAT_WIDTH:
        # v1.37 修复：旧实现是硬夹取。commitment 写 0.20 还是 0.60，经常被夹成
        # 完全同一个数字，于是提示词里“投入越高、胜负摆动越大”是句空话，
        # 各国把比例写成多少都不影响结果。改为软边界：超出战斗宽度的兵力按
        # 递减系数计入（仍然堆不出无限人海），不足下限时只补一半差额
        # （仍然抑制送死式硬冲），从而让实际投入兵力对 commitment 严格单调。
        width_lo = cell.garrison * band_lo
        width_hi = cell.garrison * band_hi
        if committed > width_hi:
            committed = width_hi + (committed - width_hi) * _HEX_OVERWIDTH_RETURN
        elif committed < width_lo:
            committed = committed + (width_lo - committed) * _HEX_UNDERWIDTH_FILL
        committed = int(min(committed, available))
    if committed <= 0:
        return None
    drained = distribute_troops(
        committed, {k: grid[k].garrison for k in own_sources}
    )
    for k, v in drained.items():
        grid[k].garrison = max(0, grid[k].garrison - v)

    garrison_before = cell.garrison
    sim_seed = int(world.simulation.random_seed)
    # v1.37 修复：旧种子只含 (sim_seed, turn, cell_key)，同一回合两国打同一格
    # 抽到完全相同的随机数，不同动作也共用一份运气。把攻方与动作并入种子。
    rng_seed = _cell_seed(
        sim_seed, turn, f"{target_key}|{attacker_id}|{action.value}", salt=0
    )
    # 随机幅度 ±0.18 相对判定阈值（±0.20 / ±0.55）过窄，力量比一旦拉开
    # 胜负就是定数，战场没有意外。放宽到 ±0.28，仍不足以让弱势方稳赢。
    seeded_random = _uniform(rng_seed, -0.28, 0.28, salt=1)

    # 2) 有效战力（攻防双方的质量/战备/士气系数与 §8.6 同构；
    # 第 4 步追加前线长度决定的补给系数，与 combat.py 的 "0.50 + 0.50 * sup" 同构）
    q_a = 0.70 + 0.60 * attacker.military_quality
    rdy_a = 0.60 + 0.60 * attacker.readiness
    mor_a = 0.65 + 0.55 * attacker.morale
    sup_a = 0.50 + 0.50 * attacker_supply
    # 第 5 步：补给线（拓扑连通性）与前线补给比率（数量充裕度）独立叠乘。
    supline_a = _HEX_SUPPLY_LINE_MIN_FACTOR + (
        1.0 - _HEX_SUPPLY_LINE_MIN_FACTOR
    ) * _clamp01(attacker_supply_line_ratio)
    attack_power = (
        committed * q_a * rdy_a * mor_a * sup_a * supline_a * _HEX_OP_FACTOR[action]
    )
    q_d = 0.70 + 0.60 * defender.military_quality
    rdy_d = 0.60 + 0.60 * defender.readiness
    mor_d = 0.65 + 0.55 * defender.morale
    sup_d = 0.50 + 0.50 * defender_supply
    supline_d = _HEX_SUPPLY_LINE_MIN_FACTOR if defender_supply_line_cut else 1.0
    terrain_factor = _HEX_TERRAIN_DEFENSE.get(cell.terrain, 1.00)
    # v1.23 收尾（§34.5）：补上工事与姿态两项，与 Region 路径同口径。
    fort_factor = hex_fortification_factor(world, cell, turn=turn)
    posture_factor, posture_reason = hex_posture_factor(defender_action)
    defense_power = (
        max(1, garrison_before)
        * q_d * rdy_d * mor_d * sup_d * supline_d
        * terrain_factor * fort_factor * posture_factor
    )
    power_ratio = attack_power / max(defense_power, 1.0)

    # 3) 无守军的格子直接进驻（不触发伤亡）
    if garrison_before <= 0:
        cell.controller_country_id = attacker_id
        cell.garrison = committed
        attacker.manpower_mobilized = max(0, attacker.manpower_mobilized - 0)
        war = world.wars.get(war_id) if war_id else None
        return CellBattleReport(
            target_key=target_key, region_id=cell.region_id,
            attacker_id=attacker_id, defender_id=defender_id,
            action=action, committed=committed, garrison_before=0,
            attack_power=round(attack_power, 3), defense_power=round(defense_power, 3),
            power_ratio=round(power_ratio, 4),
            terrain_factor=round(terrain_factor, 4),
            fortification_factor=round(fort_factor, 4),
            posture_factor=round(posture_factor, 4),
            posture_factor_reason=posture_reason,
            combat_score=round(99.0 + seeded_random, 4),
            seeded_random=round(seeded_random, 4), rng_seed=rng_seed,
            outcome=BattleOutcome.DECISIVE_ATTACKER_WIN,
            attacker_losses=0, defender_losses=0, defender_routed=0,
            control_changed=True, retreat_to={},
        )

    # 4) 有守军：判定 + 伤亡
    combat_score = math.log(max(power_ratio, 1e-9)) + seeded_random
    if combat_score >= 0.55:
        outcome = BattleOutcome.DECISIVE_ATTACKER_WIN
    elif combat_score >= 0.20:
        outcome = BattleOutcome.TACTICAL_ATTACKER_WIN
    elif combat_score >= -0.20:
        outcome = BattleOutcome.STALEMATE
    elif combat_score >= -0.55:
        outcome = BattleOutcome.ATTACK_FAILED
    else:
        outcome = BattleOutcome.ATTACK_DISASTER

    base, min_r, max_r = _HEX_CASUALTY[action]
    balance = _clamp(defense_power / max(attack_power, 1.0), 0.5, 2.0)
    att_rate = _clamp(base * math.sqrt(balance), min_r, max_r)
    def_rate = _clamp(base * 0.75 / math.sqrt(balance), min_r * 0.6, max_r)
    att_rate *= 1.0 + _uniform(rng_seed, -0.10, 0.10, salt=2)
    def_rate *= 1.0 + _uniform(rng_seed, -0.10, 0.10, salt=3)
    if outcome in (BattleOutcome.ATTACK_FAILED, BattleOutcome.ATTACK_DISASTER):
        att_rate += _uniform(rng_seed, 0.01, 0.04, salt=4)
    attacker_losses = min(committed, int(committed * max(0.0, att_rate)))
    defender_losses = min(garrison_before, int(garrison_before * max(0.0, def_rate)))

    control_changed = outcome in (
        BattleOutcome.DECISIVE_ATTACKER_WIN,
        BattleOutcome.TACTICAL_ATTACKER_WIN,
    )
    defender_routed = 0
    retreat_to: dict[str, int] = {}
    war = world.wars.get(war_id) if war_id else None

    if control_changed:
        # 胜方进驻；守方幸存撤向相邻本国格，无处可撤视为溃散（计入伤亡）
        survivors = garrison_before - defender_losses
        cell.controller_country_id = attacker_id
        cell.garrison = committed - attacker_losses
        if survivors > 0:
            havens = [
                nb.key for nb in grid_neighbors(grid, cell)
                if nb.controller_country_id == defender_id and nb.key != target_key
            ]
            if havens:
                retreat_to = distribute_troops(
                    survivors, {k: 1 for k in havens}
                )
                for k, v in retreat_to.items():
                    grid[k].garrison += v
            else:
                defender_routed = survivors
        defender_losses_total = defender_losses + defender_routed
    else:
        # 未破格：攻方幸存撤回来处（按抽取比例），守方留守减员
        refund = distribute_troops(
            committed - attacker_losses,
            {k: drained[k] for k in own_sources},
        )
        for k, v in refund.items():
            grid[k].garrison += v
        cell.garrison = max(0, garrison_before - defender_losses)
        defender_losses_total = defender_losses

    # 5) 账本扣减：mobilized 与战争累计伤亡（守恒：不造兵、不复活）
    attacker.manpower_mobilized = max(0, attacker.manpower_mobilized - attacker_losses)
    defender.manpower_mobilized = max(0, defender.manpower_mobilized - defender_losses_total)
    if war is not None:
        war.total_casualties_by_country[attacker_id] = (
            war.total_casualties_by_country.get(attacker_id, 0) + attacker_losses
        )
        war.total_casualties_by_country[defender_id] = (
            war.total_casualties_by_country.get(defender_id, 0) + defender_losses_total
        )

    return CellBattleReport(
        target_key=target_key, region_id=cell.region_id,
        attacker_id=attacker_id, defender_id=defender_id,
        action=action, committed=committed, garrison_before=garrison_before,
        attack_power=round(attack_power, 3), defense_power=round(defense_power, 3),
        power_ratio=round(power_ratio, 4),
        terrain_factor=round(terrain_factor, 4),
        fortification_factor=round(fort_factor, 4),
        posture_factor=round(posture_factor, 4),
        posture_factor_reason=posture_reason,
        combat_score=round(combat_score, 4),
        seeded_random=round(seeded_random, 4), rng_seed=rng_seed,
        outcome=outcome,
        attacker_losses=attacker_losses,
        defender_losses=defender_losses_total,
        defender_routed=defender_routed,
        control_changed=control_changed,
        retreat_to=retreat_to,
    )


# v1.20 第一步：进攻取兵的纵深（格）。只取相邻一圈时，边境上往往只有 1 格
# 贴着目标，攻方永远只能用一格的零头去撞守方的满编格，结果是每战必败。
_HEX_SUPPORT_DEPTH = 2


def _attack_source_cells(
    grid: dict[str, HexCell],
    target: HexCell,
    country_id: str,
    depth: int = _HEX_SUPPORT_DEPTH,
) -> list[str]:
    """目标格周围 ``depth`` 步内、且能经本国领土连通到达的有兵格。

    第一圈从目标格向外扩；向更深处扩展时只能经过本国控制的格，
    即预备队须沿自己的地盘开上来，不能穿越敌占区。返回值排序以保证确定性。
    """
    seen = {target.key}
    frontier = [target]
    out: list[str] = []
    for _ in range(max(1, depth)):
        nxt: list[HexCell] = []
        for cur in frontier:
            for nb in grid_neighbors(grid, cur):
                if nb.key in seen:
                    continue
                seen.add(nb.key)
                if nb.controller_country_id != country_id:
                    continue
                if nb.garrison > 0:
                    out.append(nb.key)
                nxt.append(nb)
        frontier = nxt
        if not frontier:
            break
    return sorted(out)


# ------------------------------------------------------- COMBAT 阶段主入口

def _resolve_target_cell(
    world: WorldState, country_id: str, target: str | None
) -> str | None:
    """把 AI 的输出解析成目标格：
    1. 直接是格键 ``q,r`` → 用之；
    2. 是地区 ID → 选该区内与本国相邻的最佳格（首府 > 弱驻军 > 字典序）；
    3. 缺失/无效 → 回退到引擎推荐的第一个关键目标。
    """
    grid = world.hex_grid
    if target and target in grid:
        return target
    if target and target in world.regions:
        candidates = []
        for c in world.region_hexes(target):
            if c.controller_country_id == country_id:
                continue
            if not any(
                nb.controller_country_id == country_id
                for nb in grid_neighbors(grid, c)
            ):
                continue
            candidates.append(c)
        if candidates:
            candidates.sort(
                key=lambda c: (not c.is_region_capital, c.garrison, c.key)
            )
            return candidates[0].key
    recs = recommend_targets(world, country_id)
    return recs[0].key if recs else None


def _mk_hex_event(
    world: WorldState, turn: int, seq: int, *,
    type: str, actor: list[str], subject: list[str], desc: str,
    numeric: dict, domain: EventDomain = EventDomain.WAR,
) -> DomainEvent:
    return DomainEvent(
        simulation_id=world.simulation.id, turn=turn, sequence=seq,
        phase=TurnPhase.COMBAT, domain=domain, type=type,
        actor_country_ids=actor, subject_ids=subject,
        description=desc[:2000], numeric_impact=numeric,
        visibility=EventVisibility.public(),
    )


def apply_blockade_commands(
    world: WorldState,
    turn: int,
    commands_by_country: Mapping[str, TurnCommandSet],
    *,
    seq_start: int = 0,
) -> tuple[list[DomainEvent], int]:
    """执行真实 ``BLOCKADE`` 命令并写单回合意图；无效命令只产 no-effect 事件。

    校验器只展示当时合法的路线，但路线/战争/驻军可能在执行前变化，因此 COMBAT
    必须再次逐项复核。这里故意不新增 ``ValidationCode``，兼容旧命令与旧存档。
    """
    from app.domain.civ import BlockadeMark, adjacent_blockade_cell

    events: list[DomainEvent] = []
    seq = seq_start
    routes = {
        route.route_id: route
        for route in (getattr(world, "trade_routes", None) or [])
    }
    for country_id in sorted(commands_by_country):
        for command in commands_by_country[country_id].military:
            if command.action is not MilitaryAction.BLOCKADE:
                continue
            route_id = str(command.target_id or "")
            route = routes.get(route_id)
            reason = ""
            path_cell = ""
            if route is None:
                reason = "route_not_found"
            else:
                members = set(route.pair_key.split("|"))
                if country_id in members:
                    reason = "own_route"
                elif not (members & war_enemy_country_ids(world, country_id)):
                    reason = "not_at_war_with_route_member"
                else:
                    path_cell = adjacent_blockade_cell(
                        world, country_id, route.path_cell_keys
                    )
                    if not path_cell:
                        reason = "no_adjacent_garrison"
            if reason:
                events.append(_mk_hex_event(
                    world,
                    turn,
                    seq,
                    type="military.blockade_no_effect",
                    actor=[country_id],
                    subject=[route_id or "NONE"],
                    desc=f"{country_id} 的封锁命令未生效：{reason}",
                    numeric={"reason": reason, "route_id": route_id},
                ))
                seq += 1
                continue

            marker_key = f"{route_id}|{country_id}"
            world.blockades[marker_key] = BlockadeMark(
                route_id=route_id,
                cell_key=path_cell,
                by_country_id=country_id,
                turn=int(turn),
            )
            events.append(_mk_hex_event(
                world,
                turn,
                seq,
                type="military.blockade_applied",
                actor=[country_id],
                subject=[route_id, *sorted(route.pair_key.split("|"))],
                desc=f"{country_id} 对商路 {route_id} 执行封锁",
                numeric={"route_id": route_id, "path_cell": path_cell},
            ))
            seq += 1
    return events, seq


def apply_hex_combat(
    world: WorldState,
    turn: int,
    commands_by_country: dict[str, TurnCommandSet],
    *,
    prior_events: Iterable[DomainEvent] = (),
    seq_start: int = 0,
    # v2.0 §9.4：接收执行上下文以统一四个执行入口的签名。WAR_OVERCOMMIT 的效果
    # 已在 effective_command 的 commitment 上物化，本阶段无需再读；保留参数供
    # Commit 8 的阳奉阴违检测接入，且 None 时行为与 v1.46 完全一致。
    execution_context: Mapping[str, ExecutionContext] | None = None,
) -> tuple[WorldState, list[DomainEvent], list[Battle]]:
    """COMBAT 阶段的格层入口（``hex_warfare: true`` 时替代 ``apply_combat``）。

    返回形状与 ``combat.apply_combat`` 完全一致，编排器与 SSE 无需感知差异。
    """
    events: list[DomainEvent] = []
    battles: list[Battle] = []
    seq = seq_start
    grid = world.hex_grid
    if not grid:
        return world, events, battles

    # 每回合先把账本投影到格子驻军——守恒从这里出发
    sync_hex_garrisons_from_ledger(world)
    # D-216：先以当前权威驻军执行本回合封锁命令；普通驻军本身不会生成标记。
    blockade_events, seq = apply_blockade_commands(
        world, turn, commands_by_country, seq_start=seq
    )
    events.extend(blockade_events)
    # 第 4 步：逐回合重算格层边境（"边境格自动形成前线"），供下面的供给计算使用
    sync_hex_front_borders(world)
    # 第 5 步：逐回合重算补给线连通性（HexCell.supplied），供下面的战斗折算
    # 与断补士气衰减使用。
    sync_hex_supply_lines(world)

    # 第 5 步：断补的非战斗后果——士气衰减。只对当前处于战争状态、且存在
    # 断补控制格的国家生效（和平期的孤立飞地不受影响，因为没有前线在消耗它）。
    for cid in sorted({c.controller_country_id for c in grid.values()}):
        if not war_enemy_country_ids(world, cid):
            continue
        cut_cells = hex_supply_line_cut_cells(world, cid)
        if not cut_cells:
            continue
        country = world.countries.get(cid)
        if country is None:
            continue
        morale_before = country.morale
        country.morale = _clamp01(country.morale - _HEX_SUPPLY_LINE_MORALE_PENALTY)
        _apply_front_morale_penalty(world, cid, _HEX_SUPPLY_LINE_MORALE_PENALTY)
        events.append(_mk_hex_event(
            world, turn, seq, type="military.supply_line_cut",
            actor=[cid], subject=sorted(cut_cells)[:5],
            desc=(
                f"{cid} 有 {len(cut_cells)} 个控制格未能连回首都，补给线断绝，"
                f"士气 {morale_before:.3f} -> {country.morale:.3f}"
            ),
            numeric={"cut_cell_count": len(cut_cells),
                     "morale_before": round(morale_before, 4),
                     "morale_after": round(country.morale, 4)}))
        seq += 1

    for cid in sorted(commands_by_country.keys()):
        cmd = commands_by_country[cid]
        for mil in cmd.military:
            action = mil.action
            if action not in _HEX_OP_FACTOR:
                continue
            commitment = mil.commitment
            if commitment is None:
                commitment = _HEX_DEFAULT_COMMITMENT[action]
            target_key = _resolve_target_cell(world, cid, mil.target_id)
            if target_key is None:
                events.append(_mk_hex_event(
                    world, turn, seq, type="military.action_downgraded",
                    actor=[cid], subject=[mil.target_id or "NONE"],
                    desc=f"{cid} 没有可达的敌方目标格，{action.value} 降级为 HOLD",
                    numeric={"reason": "no_reachable_target", "from": action.value,
                             "to": MilitaryAction.HOLD.value}))
                seq += 1
                continue
            cell = grid[target_key]
            defender_id = cell.controller_country_id
            if defender_id is None or defender_id == cid:
                events.append(_mk_hex_event(
                    world, turn, seq, type="military.action_downgraded",
                    actor=[cid], subject=[target_key],
                    desc=f"{target_key} 已非敌方控制，{action.value} 降级为 HOLD",
                    numeric={"reason": "target_not_enemy", "cell_key": target_key,
                             "from": action.value, "to": MilitaryAction.HOLD.value}))
                seq += 1
                continue
            if not world_at_war(world, cid, defender_id):
                events.append(_mk_hex_event(
                    world, turn, seq, type="military.action_downgraded",
                    actor=[cid], subject=[target_key],
                    desc=f"{cid} 与 {defender_id} 尚未交战，{action.value} 降级为 HOLD",
                    numeric={"reason": "not_at_war", "cell_key": target_key,
                             "defender": defender_id,
                             "from": action.value, "to": MilitaryAction.HOLD.value}))
                seq += 1
                continue

            from_cells = _attack_source_cells(grid, cell, cid)
            available = sum(grid[k].garrison for k in from_cells)
            attacker_supply_line_ratio = _attacker_supply_line_ratio(grid, from_cells)
            defender_supply_line_cut = not cell.supplied
            if int(available * commitment) <= 0:
                events.append(_mk_hex_event(
                    world, turn, seq, type="military.action_downgraded",
                    actor=[cid], subject=[target_key],
                    desc=f"{target_key} 相邻本国格无可用驻军，{action.value} 降级为 HOLD",
                    numeric={"reason": "no_adjacent_garrison", "cell_key": target_key,
                             "from": action.value, "to": MilitaryAction.HOLD.value}))
                seq += 1
                continue

            war_id = _war_id_between(world, cid, defender_id)
            front_id = _front_id_between(world, cid, defender_id) or "hexwar"
            front = world.fronts.get(front_id)

            # 第 4 步：前线长度决定补给比率，比率过低时降级启动（与 combat.py §11.10 同构）
            attacker_supply = 1.0
            defender_supply = 1.0
            if front is not None:
                attacker_supply = hex_front_supply_ratio(
                    world,
                    front,
                    cid,
                    op_mult=_HEX_OP_FACTOR.get(action, 1.0),
                    turn=turn,
                )
                defender_supply = hex_front_supply_ratio(
                    world,
                    front,
                    defender_id,
                    turn=turn,
                )
                front.supply_by_country[cid] = attacker_supply
                front.supply_by_country[defender_id] = defender_supply
            if attacker_supply < 0.40:
                events.append(_mk_hex_event(
                    world, turn, seq, type="military.action_downgraded",
                    actor=[cid], subject=[target_key],
                    desc=f"{cid} 在 {front_id} 补给不足（前线过长），{action.value} 降级为 HOLD",
                    numeric={"reason": "supply_below_0.40", "supply": attacker_supply,
                             "front_id": front_id, "cell_key": target_key,
                             "from": action.value, "to": MilitaryAction.HOLD.value}))
                seq += 1
                continue
            if action is MilitaryAction.BREAKTHROUGH and attacker_supply < 0.60:
                events.append(_mk_hex_event(
                    world, turn, seq, type="military.action_downgraded",
                    actor=[cid], subject=[target_key],
                    desc=f"{cid} 在 {front_id} 补给不足，突破降级为常规进攻",
                    numeric={"reason": "supply_below_0.60", "supply": attacker_supply,
                             "front_id": front_id, "cell_key": target_key,
                             "from": action.value, "to": MilitaryAction.ASSAULT.value}))
                seq += 1
                action = MilitaryAction.ASSAULT

            # v1.23 收尾（§34.5）：守方本回合自己下了什么命令，决定其姿态系数。
            # HOLD 的守方得 x1.08，同时在别处进攻的守方只有 x0.95。
            defender_cmd = commands_by_country.get(defender_id)
            # v1.35：本回合可能有多个主军事动作，取靠护方第 1 个槽位作为其姿态代表。
            defender_action = (
                defender_cmd.military[0].action
                if defender_cmd is not None and defender_cmd.military
                else None
            )

            report = resolve_cell_battle(
                world, attacker_id=cid, from_cells=from_cells,
                target_key=target_key, action=action,
                commitment=commitment, turn=turn, war_id=war_id,
                attacker_supply=attacker_supply, defender_supply=defender_supply,
                attacker_supply_line_ratio=attacker_supply_line_ratio,
                defender_supply_line_cut=defender_supply_line_cut,
                defender_action=defender_action,
            )
            if report is None:
                continue
            battle_id = f"battle_{uuid.uuid4().hex[:12]}"
            battle = Battle(
                id=battle_id, turn=turn,
                front_id=front_id, war_id=war_id or "hexwar",
                target_region_id=report.region_id,
                attacker_countries=[cid],
                defender_countries=[defender_id],
                action=action,
                commitment=float(commitment),
                inputs=BattleInputs(
                    committed_troops={cid: report.committed},
                    defending_troops={defender_id: report.garrison_before},
                    intelligence_factor=1.0,
                    intelligence_factor_reason="hex-layer v1",
                    posture_factor=report.posture_factor,
                    posture_factor_reason=report.posture_factor_reason,
                    surprise_bonus=0.0,
                    surprise_bonus_items=[],
                ),
                combat_score=report.combat_score,
                power_ratio=report.power_ratio,
                surprise_bonus=0.0,
                seeded_random=report.seeded_random,
                rng_seed=report.rng_seed % (2 ** 63),
                outcome=report.outcome,
                attacker_losses=report.attacker_losses,
                defender_losses=report.defender_losses,
                control_changed=report.control_changed,
            )
            battles.append(battle)
            events.append(_mk_hex_event(
                world, turn, seq, type="war.battle_resolved",
                actor=[cid], subject=[target_key, defender_id],
                # v1.37 修复（比例反馈信号）：战报里写明本次报的 commitment、
                # 实际投入与双方伤亡。state_compiler 靠 "commitment=" 把这些行
                # 挑成仪表盘上的“上回合作战投入与结果”，模型才能看到自己
                # 上一回合的比例造成了什么后果，从而有依据地调高或调低。
                desc=(
                    f"{target_key}（{report.region_id}）：{action.value}，"
                    f"投入 commitment={float(commitment):.2f}"
                    f"（实际投入 {report.committed:,} 人，"
                    f"守军 {report.garrison_before:,} 人），"
                    f"结果 {_outcome_label(report.outcome)}，"
                    f"攻方 {report.attacker_id} 伤亡 {report.attacker_losses:,} 人、"
                    f"守方 {report.defender_id} 伤亡 {report.defender_losses:,} 人"
                    + ("，已夺得该格" if report.control_changed else "，未能夺格")
                ),
                numeric={
                    "battle_id": battle_id, "front_id": front_id,
                    "war_id": war_id or "hexwar",
                    "region_id": report.region_id,
                    "cell_key": target_key,
                    "is_region_capital": cell.is_region_capital,
                    "action": action.value,
                    "commitment": float(commitment),
                    "attacker_countries": [cid],
                    "defender_countries": [defender_id],
                    "attack_power": report.attack_power,
                    "defense_power": report.defense_power,
                    "power_ratio": report.power_ratio,
                    "combat_score": report.combat_score,
                    "seeded_random": report.seeded_random,
                    "surprise_bonus": 0.0,
                    "intelligence_factor": 1.0,
                    # v1.23 收尾（§34.5）：守方三项防御乘子入事件，不再写死 1.0。
                    "terrain_factor": report.terrain_factor,
                    "fortification_factor": report.fortification_factor,
                    "posture_factor": report.posture_factor,
                    "posture_factor_reason": report.posture_factor_reason,
                    "outcome": report.outcome.value,
                    "attacker_losses": report.attacker_losses,
                    "defender_losses": report.defender_losses,
                    "attacker_losses_by_country": {cid: report.attacker_losses},
                    "defender_losses_by_country": {defender_id: report.defender_losses},
                    "defender_routed": report.defender_routed,
                    "retreat_to": report.retreat_to,
                    "control_changed": report.control_changed,
                    "rng_seed_hex": f"{report.rng_seed:016x}",
                    "attacker_supply": round(attacker_supply, 4),
                    "defender_supply": round(defender_supply, 4),
                    "attacker_supply_line_ratio": round(attacker_supply_line_ratio, 4),
                    "defender_supply_line_cut": defender_supply_line_cut,
                }))
            seq += 1

    # WITHDRAW 在本阶段末尾处理：把本国前线部署退回后方预备队，不产生伤亡。
    # v1.20 第二步：manpower_mobilized 是含前线部署的**总盘子**，撚回只是
    # 兵力在同一总量内换个位置，不能再往总盘子里加一遍（否则反复
    # 增援-撚回就能凭空变兵）。
    for cid in sorted(commands_by_country.keys()):
        cmd = commands_by_country[cid]
        for mil in cmd.military:
            if mil.action is not MilitaryAction.WITHDRAW:
                continue
                continue
            target = mil.target_id
            if not target or target not in world.fronts:
                continue
            front = world.fronts[target]
            troops = front.deployment_by_country.pop(cid, 0)
            front.readiness_by_country.pop(cid, None)
            front.morale_by_country.pop(cid, None)
            front.supply_by_country.pop(cid, None)
            front.entrenchment_by_country.pop(cid, None)
            events.append(_mk_hex_event(
                world, turn, seq, type="military.withdrew",
                actor=[cid], subject=[target],
                desc=f"{cid} 从前线 {target} 撤回 {troops} 兵",
                numeric={"front_id": target, "troops_withdrawn": troops,
                         "mobilized_after": world.countries[cid].manpower_mobilized}))
            seq += 1

    # 第 6 步：本回合全部格子战斗结算完毕后，用格层控制分布反推 Region 占领进度
    # /控制权（capital 规则或 70% 阈值触发转移，50%~70% 标记 CONTESTED）。
    ctrl_events, seq = sync_region_control_from_hexes(world, turn, seq_start=seq)
    events.extend(ctrl_events)

    return world, events, battles


__all__ = [
    "CellBattleReport",
    "HexTarget",
    "apply_hex_combat",
    "country_border_cell_count",
    "front_length",
    "hex_border_cells",
    "hex_front_supply_ratio",
    "hex_supply_line_cut_cells",
    "recommend_targets",
    "region_capital_controller",
    "region_hex_control_counts",
    "resolve_cell_battle",
    "sync_hex_front_borders",
    "sync_hex_garrisons_from_ledger",
    "sync_hex_supply_lines",
    "sync_region_control_from_hexes",
    "war_enemy_country_ids",
    "world_at_war",
]
