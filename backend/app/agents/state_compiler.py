"""belief state → DecisionPackage（施工步骤 4）。

职责：从本国可见的事实编译出 9 个段：
[ROLE] [MEMORY] [CURRENT_DASHBOARD] [ACTIVE_RELATIONS] [WAR_SITUATION]
[CHANGES_SINCE_LAST_TURN] [ACTIVE_COMMITMENTS] [LEGAL_ACTIONS] [OUTPUT_PROTOCOL]

硬约束（§6.6 修订）：
- **本国**指标必须以精确数值呈现，与前端本国面板同源；档位词只能作为数字后的注释。
- 不可写入**他国**精确兵力/财政真值：只能以档位词或区间呈现。
- 不得写入其他国家的秘密消息；秘密消息仅对收件人可见。
- LEGAL_ACTIONS 不得包含因前置不满足而不可用的动作（§11.6/11.22）。
- MAIN_ACTION 需列的可选 target ID 完全确定性排序按 §11.22。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from app.agents.action_costs import can_afford_fortify
from app.agents.bands import magnitude_band, negotiation_band, normalized_band
from app.agents.memories import MemoryEntry, MemoryStore
from app.domain.advisories import (
    DEFAULT_ADVISORIES,
    DEFAULT_DISCOURAGED_ACTIONS,
)
from app.domain.enums import (
    GovernmentStatus,
    MilitaryAction,
    ProposalStatus,
    TreatyType,
    WarStatus,
)
from app.domain.models import Country, Region
from app.domain.world import WorldState

# v1.34：主军事动作里进攻目标列表是逗号分隔的裸坐标 "q,r"连成一串，很难看清每个坐标对的界限。
# 展示时把每个坐标对用括号包起来（如 (-2,1)），仅是视觉分隔，不附加其他信息；
# v1.35：TARGET 也改成必须连括号一并回填（如 (-2,1)），与提示词里的坐标写法保持一致。


@dataclass
class RelationLine:
    country_id: str
    country_name: str
    relation: str  # "盟友" / "中立" / "敌对" ...
    treaty_digest: str
    reputation_band: str


@dataclass
class WarBlock:
    war_id: str
    opponent_ids: list[str]
    goal_digest: str
    front_band: str
    war_score_band: str  # "优势" / "均势" / "劣势"
    negotiation_pressure_band: str  # "低" / "中" / "高"
    # §6.6：本国已知的精确值（前线部署 / 补给 / 工事 / 战备 / 士气 / 自身伤亡）。
    front_lines: list[str] = field(default_factory=list)
    own_deployed: int = 0
    own_casualties: int = 0
    war_score: float = 0.5
    negotiation_pressure: float = 0.0
    # v1.34.4: front_cells 用于在提示词中用前线坐标代替内部 war_id。
    front_cells: list[str] = field(default_factory=list)


@dataclass
class LegalActionSet:
    main_military: list[tuple[str, list[str]]]  # (action_name, target_ids)
    diplomatic: list[tuple[str, list[str]]]
    inbound_proposals: list[str] = field(default_factory=list)  # 待响应的入站提议（可读行）
    # v1.1 六边形地图升级（§25.6）：候选地区的“地形/归属/缩略图位置”参考行，仅在地区带 hex_center 时出现；
    # 不改变 main_military/diplomatic 中的目标 ID 原文，向后兼容旧场景（无 hex 数据时恒为空列表）。
    region_notes: list[str] = field(default_factory=list)
    # v1.37 修复：进攻候选格的归属国说明。提示词旧版只给 (-1,0) 这样的裸坐标，
    # 模型看不出这格是谁的，于是“对 A 宣战、却去打 B 的格”，被校验器判非法。
    attack_target_owners: list[str] = field(default_factory=list)
    # v1.25：格层模式标记。提示词据此决定 TARGET 说明该说“填格键 q,r”还是
    # “填列出的 ID 原文”——两种世界都存在，说错一种即是格式错误来源。
    hex_mode: bool = False
    # X-A-4：封锁目标只经 A 侧 ``country_blockade_targets`` 投影进入朝廷层。
    # B 不直接读取 ``world.trade_routes``；这里保存已获准公开的路线说明与截断量。
    blockade_target_notes: list[str] = field(default_factory=list)
    blockade_targets_truncated: int = 0


@dataclass
class DecisionPackage:
    country_id: str
    turn: int
    max_turns: int
    country_name: str
    persona: dict
    # v1.14：原 long_term_goals / red_lines 已删除，改为全局统一的建议事项 / 不建议的事项，
    # 两份清单对所有国家一致且完整下发（不抽取、不截断）。
    advisories: list[str]
    discouraged_actions: list[str]
    memory_lines: list[str]
    dashboard: dict  # 所有字段均为档位词
    relations: list[RelationLine]
    wars: list[WarBlock]
    changes: list[str]  # ≤ 12 条事件描述
    commitments: list[str]
    legal_actions: LegalActionSet
    commitment_ranges: dict[str, tuple[float, float]]
    # v1.1 六边形地图升级（§25.6）：固定尺寸缩略坐标地图，仅在世界含 hex_center 数据时生成；
    # 旧场景（无 hex 数据）恒为 None，附加到 WAR_SITUATION 末尾，不影响原有文本。
    mini_map: str | None = None
    # v1.37 修复（比例雷同的反馈信号）：上回合作战的“投入比例 + 结果”回读行。
    combat_feedback: list[str] = field(default_factory=list)
    # v1.43 修复（重要数据消失）：上回合经济结算（税收/贸易/粮食/军费/财政危机/
    # 饥荒）回读行。原先这些行混在会被裁剪的 changes 里，一旦外交信件把
    # CHANGES_SINCE_LAST_TURN 挤满，_prioritize_changes 又把它们排到队尾，
    # 就会被裁剪逻辑整段静默吃掉——本国国库/粮食变化因此“莫名其妙消失”。
    # 现比照 combat_feedback，单独跟着仪表盘走，不参与 CHANGES 裁剪。
    economic_feedback: list[str] = field(default_factory=list)


def _relation_label(observer_id: str, other_id: str, world: WorldState) -> str:
    for war in world.wars.values():
        if war.status != WarStatus.ACTIVE:
            continue
        if observer_id in war.attackers and other_id in war.defenders:
            return "敌对"
        if observer_id in war.defenders and other_id in war.attackers:
            return "敌对"
    for ag in world.agreements.values():
        if not ag.active:
            continue
        parties = set(ag.parties)
        if observer_id in parties and other_id in parties:
            if ag.type == TreatyType.ALLIANCE:
                return "盟友"
            if ag.type in (TreatyType.NON_AGGRESSION, TreatyType.TRADE):
                return "友好"
            if ag.type in (TreatyType.PEACE, TreatyType.CEASEFIRE):
                return "官方和平"
    return "中立"


def _treaty_digest(observer_id: str, other_id: str, world: WorldState) -> str:
    active = [
        ag for ag in world.agreements.values()
        if ag.active and observer_id in ag.parties and other_id in ag.parties
    ]
    if not active:
        return "无条约"
    return "/".join(ag.type.value for ag in active)


def _magnitude_ratio(current: int, initial: int) -> float:
    if initial <= 0:
        return 0.0
    return current / initial


def _pruned_attack_targets(country_id: str, world: WorldState) -> list[str]:
    """对本国控制区邻接、或与本国交战国家的地区。按 industrial_output 降序 + id 字典序前 3。"""
    my_controlled = {
        r.id for r in world.regions.values() if r.controller_country_id == country_id
    }
    enemy_countries: set[str] = set()
    for war in world.wars.values():
        if war.status != WarStatus.ACTIVE:
            continue
        if country_id in war.attackers:
            enemy_countries.update(war.defenders)
        if country_id in war.defenders:
            enemy_countries.update(war.attackers)
    candidates = []
    for r in world.regions.values():
        if r.controller_country_id == country_id:
            continue
        touches = any(nb in my_controlled for nb in r.neighbors)
        if not touches:
            continue
        # Defect-FF：无敌国时不得退化为“所有邻接非本国地区”，否则宣告的目标会被
        # 判官以 TARGET_NOT_AT_WAR 全数拒掩（违反本模块硬约束：LEGAL_ACTIONS
        # 不得包含因前置不满足而不可用的动作，§11.6/11.22）。
        if r.controller_country_id not in enemy_countries:
            continue
        candidates.append(r)
    candidates.sort(key=lambda r: (-r.industrial_output, r.id))
    return [r.id for r in candidates[:3]]


def _war_intent_attack_targets(country_id: str, world: WorldState) -> list[str]:
    """§26.1 先手反惩罚：和平期可被“宣战+同回合开打”命中的邻接地区。

    旧机制下 DECLARE_WAR 与进攻必须分两回合：宣战当回合无法进攻，等于向对手
    预告意图、白送一回合让它 FORTIFY，开战第一步是纯自伤。这是 56 次决策零宣战
    的首要成因。因回合流水线中 DIPLOMACY 相位先于 COMBAT 结算，同一回合内
    宣战建立的战争在打仗时已生效，因此“突袭”在引擎层是自洽的。

    这里只列出**尚未交战**的邻国地区；已交战的走原有 _pruned_attack_targets。
    校验器侧要求同一决策里必须携带对该国的 DECLARE_WAR，因此不违反 §11.6。
    """
    my_controlled = {
        r.id for r in world.regions.values() if r.controller_country_id == country_id
    }
    enemy_countries: set[str] = set()
    for war in world.wars.values():
        if war.status != WarStatus.ACTIVE:
            continue
        if country_id in war.attackers:
            enemy_countries.update(war.defenders)
        if country_id in war.defenders:
            enemy_countries.update(war.attackers)
    candidates = []
    for r in world.regions.values():
        holder = r.controller_country_id
        if holder == country_id or holder is None:
            continue
        if holder in enemy_countries:
            continue  # 已开战的走常规路径，不重复列出
        if holder not in world.countries:
            continue
        if not any(nb in my_controlled for nb in r.neighbors):
            continue
        candidates.append(r)
    candidates.sort(key=lambda r: (-r.industrial_output, r.id))
    return [r.id for r in candidates[:3]]


def _fortifiable_regions(country_id: str, world: WorldState) -> list[str]:
    lst = [
        r for r in world.regions.values()
        if r.controller_country_id == country_id and r.fortification_level < 4
        and can_afford_fortify(world, country_id, r)
    ]
    lst.sort(key=lambda r: (r.fortification_level, r.id))
    return [r.id for r in lst[:3]]


def _own_fronts(country_id: str, world: WorldState) -> list[str]:
    fronts = [
        f for f in world.fronts.values()
        if country_id in f.side_a_countries or country_id in f.side_b_countries
    ]
    fronts.sort(key=lambda f: f.id)
    return [f.id for f in fronts]


def _border_regions(country_id: str, world: WorldState) -> list[str]:
    """和平期前沿：本国控制、且与他国控制区接壤的地区（§8.2 修订 / §11.22）。按 id 升序。"""
    out: list[str] = []
    for r in world.regions.values():
        if r.controller_country_id != country_id:
            continue
        for nb_id in r.neighbors:
            nb = world.regions.get(nb_id)
            if nb and nb.controller_country_id is not None and nb.controller_country_id != country_id:
                out.append(r.id)
                break
    return sorted(out)


def _diplomatic_targets(country_id: str, world: WorldState) -> list[str]:
    # v1.23 收尾（§35.5 第 1 条）：已出局的国家不再是合法外交对象。
    # 否则 AI 会把每回合仅有的两个外交名额（§26.2）反复烧在一个
    # 既无领土也无法回应的已亡国身上。
    other = [
        c.id for c in world.countries.values()
        if c.id != country_id and world.is_country_active(c.id)
    ]
    other.sort()
    return other


def _border_features_digest(region: Region) -> str | None:
    """§25.5：将 border_features（相邻地区 ID -> 边界地形标签列表）消费为短文案，供拼入地区描述行。
    没有标签时返回 None（旧场景/无相邻特征时不影响原有文本）。最多取 3 个邻居避免过长。"""
    bf = getattr(region, "border_features", None) or {}
    parts: list[str] = []
    for neighbor_id in sorted(bf.keys()):
        labels = bf.get(neighbor_id) or []
        if not labels:
            continue
        parts.append(f"经{'/'.join(labels)}与{neighbor_id}接壤")
        if len(parts) >= 3:
            break
    if not parts:
        return None
    return "，".join(parts)


def _region_descriptor(region: Region, frame: tuple[int, int, int] | None = None) -> str | None:
    """§25.6：地区“地形+归属+缩略图位置”参考行；仅在地区带 hex_center 时返回，否则返回 None（向后兼容）。
    §25.5：若该地区带 border_features，在位置后追加边界特征文案（如“经山地屏障与 xxx 接壤”），使生成器写入的标签真正进入提示词。"""
    hc = getattr(region, "hex_center", None)
    if not hc or len(hc) != 2:
        return None
    terrain_text = getattr(region.terrain, "value", region.terrain)
    owner = region.controller_country_id or region.owner_country_id
    base = f"{region.id}：{terrain_text}/{owner}"
    # v1.18：删除裸轴向坐标 @ (q,r)。它与下面的（行,列）是两套并行坐标系，
    # 模型无法在缩略图上定位它，实际回复中也从未引用过，只会占预算并制造歧义。
    # 保留与缩略图逐字对应的（行,列），使“地图 + 参考行”仍是同一套编号。
    if frame is not None:
        row, col = _mini_map_coords(hc, frame)
        base += f"｜缩略图(行{row},列{col})"
    border_digest = _border_features_digest(region)
    if border_digest:
        base += f"；{border_digest}"
    return base


def _region_notes_for(world: WorldState, region_ids: Iterable[str]) -> list[str]:
    frame = _mini_map_frame(world)
    seen: list[str] = []
    notes: list[str] = []
    for rid in region_ids:
        if rid in seen:
            continue
        seen.append(rid)
        region = world.regions.get(rid)
        if region is None:
            continue
        desc = _region_descriptor(region, frame)
        if desc:
            notes.append(desc)
    return notes


# §25.6 缩略地图坐标系：col = 2q + r、row = r。
# 前端 hexToPixel 为 pointy-top：x ∝ √3·q + √3/2·r，y ∝ 1.5·r，
# 与上式同构，因此提示词里的缩略图与前端 SVG 地图是同一张图，只是把像素换成字符。
_MINI_MAP_MAX_ROWS = 41
_MINI_MAP_MAX_COLS = 81


def _mini_map_axis(q: int, r: int) -> tuple[int, int]:
    """轴向坐标 -> 缩略图（列, 行）。"""
    return 2 * q + r, r


def _mini_map_control(world: WorldState) -> dict[tuple[int, int], tuple[str, str]]:
    """收集全世界每一格 -> （实控国, 名义所有国）。

    优先读 world.hex_grid：§27 第 3 步之后战斗只翻转单个格的控制权，格层才是
    控制权的唯一真相；旧实现只看 region.controller，因此缩略图完全看不见格层易手。
    无网格的旧场景退化为 Region 层（hex_cells，否则 hex_center 单格）。
    """
    out: dict[tuple[int, int], tuple[str, str]] = {}
    grid = getattr(world, "hex_grid", None) or {}
    if grid:
        for cell in grid.values():
            out[_mini_map_axis(int(cell.q), int(cell.r))] = (
                cell.controller_country_id,
                cell.owner_country_id,
            )
        return out
    for region in world.regions.values():
        owner = region.owner_country_id
        controller = region.controller_country_id or owner
        hex_cells = getattr(region, "hex_cells", None) or []
        if hex_cells:
            for cell in hex_cells:
                if cell is not None and len(cell) == 2:
                    out[_mini_map_axis(int(cell[0]), int(cell[1]))] = (controller, owner)
            continue
        hc = getattr(region, "hex_center", None)
        if hc and len(hc) == 2:
            out[_mini_map_axis(int(hc[0]), int(hc[1]))] = (controller, owner)
    return out


def _mini_map_contested(world: WorldState) -> set[tuple[int, int]]:
    """与交战国控制格直接相邻的格（即真实接触面）。"""
    grid = getattr(world, "hex_grid", None) or {}
    if not grid:
        return set()
    enemies_of: dict[str, set[str]] = {}
    out: set[tuple[int, int]] = set()
    for cell in grid.values():
        cid = cell.controller_country_id
        if cid not in enemies_of:
            enemies_of[cid] = world.active_war_enemies(cid)
        enemies = enemies_of[cid]
        if not enemies:
            continue
        for nb in world.hex_neighbors_of(cell):
            if nb.controller_country_id in enemies:
                out.add(_mini_map_axis(int(cell.q), int(cell.r)))
                break
    return out


def _mini_map_cells(world: WorldState) -> dict[tuple[int, int], str]:
    """收集全世界每一个六边形格 -> 实控国（与前端着色同源）。"""
    return {k: v[0] for k, v in _mini_map_control(world).items()}


def _mini_map_frame(world: WorldState) -> tuple[int, int, int] | None:
    """返回（列原点, 行原点, 缩放步长），供地图与坐标参考共用同一套行列号。"""
    cells = _mini_map_cells(world)
    if not cells:
        return None
    col_min = min(c for c, _ in cells)
    col_max = max(c for c, _ in cells)
    row_min = min(r for _, r in cells)
    row_max = max(r for _, r in cells)
    rows_needed = row_max - row_min + 1
    cols_needed = col_max - col_min + 1
    step = 1
    if rows_needed > _MINI_MAP_MAX_ROWS or cols_needed > _MINI_MAP_MAX_COLS:
        step = max(
            -(-rows_needed // _MINI_MAP_MAX_ROWS),
            -(-cols_needed // _MINI_MAP_MAX_COLS),
        )
    return col_min, row_min, step


def _mini_map_coords(hc, frame: tuple[int, int, int]) -> tuple[int, int]:
    """把地区中心换算为缩略图的（行, 列），与 _build_mini_map 用同一公式。"""
    col_min, row_min, step = frame
    col, row = _mini_map_axis(int(hc[0]), int(hc[1]))
    return (row - row_min) // step, (col - col_min) // step


def _country_symbols(world: WorldState) -> dict[str, str]:
    return {
        cid: chr(ord("A") + i)
        for i, cid in enumerate(sorted(world.countries.keys())[:26])
    }


def _build_mini_map(
    world: WorldState, *, include_war_contacts: bool = True
) -> str | None:
    """§25.6：逐格渲染整张世界地图，与前端所见完全一致。

    旧实现只把每个地区的 hex_center 采样到 15x15 网格（一个地区 = 1 个字符），
    丢弃了全部 hex_cells，也丢弃了领土形状与接壤关系，因此与前端完全对不上。
    现在改为渲染每一格。坐标直接取自 hex_cells，不做归一化拉伸，
    因此领土连通性、飞地、前线接触面均与前端一致；也不再需要螺旋避让，
    因为不同格子天然不会撞格。仅在地图大到超出上限时整数倍缩放。
    """
    cells = _mini_map_cells(world)
    frame = _mini_map_frame(world)
    if not cells or frame is None:
        return None
    col_min, row_min, step = frame
    symbol_of = _country_symbols(world)
    control = _mini_map_control(world)

    def _fold(c: int, r: int) -> tuple[int, int]:
        return ((c - col_min) // step, (r - row_min) // step)

    if step > 1:
        folded: dict[tuple[int, int], str] = {}
        for (c, r), owner in sorted(cells.items()):
            folded.setdefault(_fold(c, r), owner)
        grid = folded
    else:
        grid = {(c - col_min, r - row_min): owner for (c, r), owner in cells.items()}
    occupied = {
        _fold(c, r) for (c, r), (ctrl, own) in control.items() if ctrl != own
    }
    # 接触面是由「谁正与谁交战」推导出的战术信息，不是地图本体。领袖链路
    # 默认保留它；四席共享的公开地图会明确关闭，避免把前线坐标泄给不看战线的席位。
    contested = (
        {_fold(c, r) for (c, r) in _mini_map_contested(world)}
        if include_war_contacts
        else set()
    )

    col_max = max(c for c, _ in grid)
    row_max = max(r for _, r in grid)

    lines: list[str] = []
    for row in range(row_max + 1):
        buf = [" "] * (col_max + 1)
        for col in range(col_max + 1):
            owner = grid.get((col, row))
            if owner is not None:
                sym = symbol_of.get(owner, "?")
                # 小写 = 该格被 sym 国实际控制、但名义上不属于它（正在占领）。
                buf[col] = sym.lower() if (col, row) in occupied else sym
        lines.append(f"{row:>2}|" + "".join(buf).rstrip())

    legend = "；".join(
        f"{sym}={world.countries[cid].name}"
        for cid, sym in symbol_of.items()
        if cid in world.countries
    )
    header = (
        "全局六边形地图（每个字母 = 1 个六边形格；"
        "行号在左，列号为字符所在列；同行相邻格相差 2 列，"
        "上下行错开 1 列）"
    )
    if step > 1:
        header += f"；本图按 {step}:1 缩放"
    footer = "（格键 q,r 与本图的换算：行 = r，列 = 2q + r；反推 q = (列 - 行) / 2）"
    nl = chr(10)
    parts = [
        header,
        nl.join(lines),
        "图例：" + legend,
        "大写 = 该国自有领土；小写 = 该国正在占领的他国领土；"
        "空白 = 海洋或内海：无陆地可占，既不能进攻也不能驻防，行军须绕行",
    ]
    if contested:
        limit = 40
        shown = sorted(contested, key=lambda x: (x[1], x[0]))[:limit]
        coords = "、".join(f"({r},{c})" for (c, r) in shown)
        more = "" if len(contested) <= limit else f" 等共 {len(contested)} 格"
        parts.append("交战接触面（与交战国直接相邻的格，行,列）：" + coords + more)
    parts.append(footer)
    return nl.join(parts)


# ---------------------------------------------------------------- v1.24 全面格层化
# 背景：v1.20 起进攻目标已经是格键 "q,r"，但 LEGAL_ACTIONS 的参考行仍然走
# _region_notes_for。它拿格键去 world.regions 里查，查不到就静默丢弃，于是
# 「目标地区参考」对进攻目标一行都不输出——AI 看到三个坐标却没有任何关于
# 这三个坐标的说明。同时 FORTIFY / REINFORCE_FRONT / RECON / RAID_SUPPLY /
# WITHDRAW 仍然收地区 ID 与前线 ID，一份提示词里并存三套目标命名空间。
# 这里统一为：军事目标一律是格键，参考行逐格给出，校验器负责翻回 Region/Front。

def _own_border_cells(country_id: str, world: WorldState) -> list[str]:
    """本国控制、且与他国控制格直接相邻的格（和平期前沿部署 / 侦察的落点）。"""
    out: list[str] = []
    for cell in (getattr(world, "hex_grid", None) or {}).values():
        if cell.controller_country_id != country_id:
            continue
        if any(
            nb.controller_country_id not in (None, country_id)
            for nb in world.hex_neighbors_of(cell)
        ):
            out.append(cell.key)
    return sorted(out)


def _own_front_cells(country_id: str, world: WorldState, limit: int = 6) -> list[str]:
    """本国在各条前线上的己方边境格（由 §27.2 sync_hex_front_borders 逐回合刷新）。"""
    grid = getattr(world, "hex_grid", None) or {}
    out: list[str] = []
    for f in sorted(world.fronts.values(), key=lambda f: f.id):
        if country_id in f.side_a_countries:
            out.extend(f.border_cells_a)
        elif country_id in f.side_b_countries:
            out.extend(f.border_cells_b)
    return sorted({k for k in out if k in grid})[:limit]


def _fortifiable_cells(country_id: str, world: WorldState, limit: int = 3) -> list[str]:
    """可加固的格：本国控制、所属地区亦由本国控制且要塞未满级。

    排序：前沿格优先 > 要塞等级低优先 > 键名字典序（确定性）。
    """
    borders = set(_own_border_cells(country_id, world))
    cands: list[tuple[bool, int, str]] = []
    for cell in (getattr(world, "hex_grid", None) or {}).values():
        if cell.controller_country_id != country_id:
            continue
        region = world.regions.get(cell.region_id)
        if region is None or region.controller_country_id != country_id:
            continue
        if region.fortification_level >= 4:
            continue
        # LEGAL_ACTIONS 是“现在可执行”的清单，不是愿望菜单。真实压力局中
        # 国库归零后仍反复列出 FORTIFY，造成 16 次可避免的语义修复。
        if not can_afford_fortify(world, country_id, region):
            continue
        cands.append((cell.key not in borders, region.fortification_level, cell.key))
    cands.sort()
    return [k for _, _, k in cands[:limit]]


def build_legal_actions(country_id: str, world: WorldState) -> LegalActionSet:
    hex_mode = bool(getattr(world, "hex_warfare", False)) and bool(
        getattr(world, "hex_grid", None)
    )
    attack_targets = _pruned_attack_targets(country_id, world)
    war_intent_targets = _war_intent_attack_targets(country_id, world)
    fort_targets = _fortifiable_regions(country_id, world)
    fronts = _own_fronts(country_id, world)
    borders = _border_regions(country_id, world)
    dip_targets = _diplomatic_targets(country_id, world)

    main: list[tuple[str, list[str]]] = []
    attack_target_owners: list[str] = []
    blockade_target_notes: list[str] = []
    blockade_targets_truncated = 0
    # §26.1：进攻目标 = 已交战目标 + 可“宣战即开打”的邻国目标（后者需同回合 DECLARE_WAR）。
    all_attack_targets = attack_targets + [
        t for t in war_intent_targets if t not in attack_targets
    ]
    if hex_mode:
        # §27 第 3 步：格层战争时 AI 只从引擎推荐的 ≤3 个关键格中选择，
        # 避免 168 个格子撑爆 LEGAL_ACTIONS 预算（§16.2）。
        # 函数局部导入：app.engine 包初始化会拉起编排器链路，模块级导入会成环。
        from app.engine.hexwar import recommend_targets as _recommend_hex_targets
        # v1.20 第一步：§26.1 的“宣战即开打”邻国也必须进入候选。否则
        # recommend_targets 只认已交战敌国，格层模式下开战前进攻选项恒为空，
        # AI 永远无法主动发起战争（校验器侧本就允许同回合宣战突袭）。
        intent_countries = {
            world.regions[rid].controller_country_id
            for rid in war_intent_targets
            if rid in world.regions and world.regions[rid].controller_country_id
        }
        _hex_targets = _recommend_hex_targets(
            world, country_id, extra_enemy_country_ids=intent_countries,
        )
        all_attack_targets = [t.key for t in _hex_targets]
        # v1.35：展示用标签均带括号；TARGET 现在要求连同括号一并回填。
        attack_target_labels = [f"({t.key})" for t in _hex_targets]
        # v1.37 修复：逐个候选格标出归属国与交战状态。这是格式修复的主要来源：
        # 推荐格可以跳多个国家，而校验器只认本回合被宣战/已交战那一国的格，
        # 提示词却从未写过每格属于谁。
        from app.engine.hexwar import war_enemy_country_ids as _war_enemies

        _enemy_ids = set(_war_enemies(world, country_id))
        for t in _hex_targets:
            _owner = t.controller_country_id or "无主"
            if _owner in _enemy_ids:
                _state = "已交战，可直接进攻"
            else:
                _state = f"尚未交战，需在同一决策里对 {_owner} DECLARE_WAR 才能打"
            attack_target_owners.append(f"({t.key}) 属于 {_owner}（{_state}）")
        # v1.24：非进攻类军事动作的目标同样改为格键，使整份提示词只存在
        # 一套坐标语言。校验器（action_validator）负责把格键翻回它所属的
        # Region / Front，引擎侧结算语义保持不变。
        _fort_cells = _fortifiable_cells(country_id, world)
        if _fort_cells:
            fort_targets = [f"({c})" for c in _fort_cells]
        _front_cells = _own_front_cells(country_id, world)
        if _front_cells:
            fronts = [f"({c})" for c in _front_cells]
        _border_cells = _own_border_cells(country_id, world)
        if _border_cells:
            # v1.34.4: 与 front 重复的排除比对需要在加括号之前作用于原始格键，
            # 否则 fronts 已加括号导致比对永远不命中。
            borders = [f"({b})" for b in _border_cells if b not in set(_front_cells)][:6]
    if all_attack_targets:
        _attack_labels = attack_target_labels if hex_mode else all_attack_targets
        main.append((MilitaryAction.PROBE.value, _attack_labels))
        main.append((MilitaryAction.ASSAULT.value, _attack_labels))
        main.append((MilitaryAction.BREAKTHROUGH.value, _attack_labels))
    if fort_targets:
        main.append((MilitaryAction.FORTIFY.value, fort_targets))
    # REINFORCE_FRONT / RECON：战时针对本国前线，和平期可针对边境地区做前沿部署 / 侦察（§8.2 修订 / §11.22）。
    reinforce_recon_targets = fronts + borders
    if reinforce_recon_targets:
        main.append((MilitaryAction.REINFORCE_FRONT.value, reinforce_recon_targets))
        main.append((MilitaryAction.RECON.value, reinforce_recon_targets))
    if fronts:
        main.append((MilitaryAction.RAID_SUPPLY.value, fronts))
        main.append((MilitaryAction.WITHDRAW.value, fronts))

    # X-A-4：封锁路线的唯一读取面由 A6/A6.1 正式交付。限制值同样走规则包
    # 访问器；这两条边界共同保证 B 不把 ``world.trade_routes`` 变成第二真源。
    from app.domain.civ import country_blockade_targets
    from app.domain.court_ruleset import max_blockade_targets_listed

    blockade_limit = max_blockade_targets_listed(world)
    blockade_targets, blockade_targets_truncated = country_blockade_targets(
        world, country_id, blockade_limit
    )
    if blockade_targets:
        main.append(
            (
                MilitaryAction.BLOCKADE.value,
                [target.route_id for target in blockade_targets],
            )
        )
        blockade_target_notes = [
            (
                f"{target.route_id}｜贸易对 {target.pair_key}｜"
                f"最近可封锁格 {target.nearest_cell_key or 'NONE'}｜"
                f"现状 {target.status.value}"
            )
            for target in blockade_targets
        ]
    main.append((MilitaryAction.MOBILIZE.value, []))
    main.append((MilitaryAction.HOLD.value, []))

    # v1.25：删除「目标参考」。它逐行重复全局逐格地图已经给出的位置信息，
    # 吃掉 LEGAL_ACTIONS 预算却不提供模型无法自行推出的事实；格键与地图的
    # 定位关系改由地图页脚的换算规则（行 = r，列 = 2q + r）一行承担。
    region_notes: list[str] = []

    # 待响应的入站提议（§11.27）：让收件国既能看到、也能回应。
    pending = [
        pr
        for pr in world.proposals.values()
        if pr.status is ProposalStatus.PENDING and country_id in pr.recipients
    ]
    pending.sort(key=lambda pr: (pr.created_turn, pr.id))
    pending_senders = sorted({pr.sender for pr in pending})
    inbound_lines: list[str] = []
    for pr in pending:
        line = f"{pr.sender} 向你提出 {pr.type}（第 {pr.expires_turn} 回合前有效）"
        # v1.35：对方提议时带的说明文字要原样送到本国提醒里，不能只存在事件日志里。
        if getattr(pr, "content", None):
            line += f"，说明：{pr.content}"
        inbound_lines.append(line)

    # 本国是否已卷入战争——参战召集仅在战时才有意义（§11.6：不宣告前置不满足的动作）。
    at_war = any(
        w.status == WarStatus.ACTIVE
        and (country_id in w.attackers or country_id in w.defenders)
        for w in world.wars.values()
    )

    # 外交动作：枚举常用类别 + 完整目标国列表；密信恒可用，参战召集仅战时提供。
    dip: list[tuple[str, list[str]]] = [
        ("SEND_PUBLIC_MESSAGE", dip_targets),
        ("SEND_SECRET_MESSAGE", dip_targets),
        ("PROPOSE_ALLIANCE", dip_targets),
        ("PROPOSE_NON_AGGRESSION", dip_targets),
        ("PROPOSE_TRADE", dip_targets),
        ("DECLARE_WAR", dip_targets),
        ("PROPOSE_PEACE", dip_targets),
    ]
    if at_war:
        dip.append(("CALL_TO_ARMS", dip_targets))
    # 仅当确实有待响应提议时才提供接受 / 拒绝，对象为发起国 ID。
    if pending_senders:
        dip.append(("ACCEPT_PROPOSAL", pending_senders))
        dip.append(("REJECT_PROPOSAL", pending_senders))
    dip.append(("NONE", []))
    return LegalActionSet(
        main_military=main,
        diplomatic=dip,
        inbound_proposals=inbound_lines,
        region_notes=region_notes,
        attack_target_owners=attack_target_owners,
        hex_mode=hex_mode,
        blockade_target_notes=blockade_target_notes,
        blockade_targets_truncated=blockade_targets_truncated,
    )


def _initial_magnitude_baselines(world: WorldState, country_id: str) -> dict:
    """将初始量级估算为当前值。仅供本实现使用（后续可接入真实初值）。"""
    c = world.countries[country_id]
    return {
        "treasury": max(1, c.treasury or 1),
        "food_stock": max(1, c.food_stock or 1),
        "manpower_available": max(1, c.manpower_available or 1),
        "manpower_mobilized": max(1, c.manpower_mobilized or 1),
    }


def compile_decision_package(
    *,
    country_id: str,
    world: WorldState,
    memory_store: MemoryStore,
    changes_last_turn: Iterable[str] = (),
    turn: int | None = None,
    baselines: dict | None = None,
) -> DecisionPackage:
    if country_id not in world.countries:
        raise KeyError(f"country {country_id!r} not in world")
    c: Country = world.countries[country_id]
    baselines = baselines or _initial_magnitude_baselines(world, country_id)
    # 决策发生在 SNAPSHOT 之前，此刻 world.simulation.current_turn 仍是上一回合，
    # 直接渲染会让提示词显示“回合：N-1”。编排器已经知道本回合号，显式传进来。
    _pkg_turn = int(turn) if turn is not None else world.simulation.current_turn

    # §26：把终局计分暴露给模型。没有可见的终局目标，agent 的理性最优解
    # 就是永不进攻（v1.5 诊断：56 次决策 DECLARE_WAR 零选择）。
    # 局部导入：app.engine.__init__ 会拉起 turn_orchestrator → decision_service
    # → prompt_builder → state_compiler，模块级导入会形成循环。
    from app.engine.scoring import (
        ECONOMY_DIMINISHING_EXPONENT,
        FOOD_GOLD_VALUE,
        GOLD_PER_POINT,
        POINTS_PER_HEX,
        compute_scores,
    )

    _board = compute_scores(world)
    _me = next(
        (e for e in _board.entries if e.country_id == country_id),
        None,
    )

    dashboard = {
        "turn": _pkg_turn,
        "max_turns": world.simulation.max_turns,
        # §26 终局计分（绝对值）。全部是本国自己的数据，不含任何他国财政信息，
        # 也不含全世界总量（份额制时那个分母等于泄露总盘子）。
        "score": round(_me.score, 2) if _me else None,
        "score_rank": _me.rank if _me else None,
        "score_country_count": len(_board.entries),
        "score_territory_hexes": _me.territory_hexes if _me else 0,
        "score_territory_points": round(_me.territory_points, 2) if _me else 0.0,
        "score_economy_value": round(_me.economy_value, 1) if _me else 0.0,
        "score_economy_points": round(_me.economy_points, 2) if _me else 0.0,
        "score_points_per_hex": POINTS_PER_HEX,
        "score_gold_per_point": GOLD_PER_POINT,
        "score_food_gold_value": FOOD_GOLD_VALUE,
        "score_economy_exponent": ECONOMY_DIMINISHING_EXPONENT,
        # §6.6：本国精确数值（与前端本国面板同源）
        "treasury": c.treasury,
        "income_per_turn": c.income_per_turn,
        "food_stock": c.food_stock,
        "industry": round(c.industry, 3),
        "stability": round(c.stability, 3),
        "war_exhaustion": round(c.war_exhaustion, 3),
        "diplomatic_reputation": round(c.diplomatic_reputation, 3),
        "manpower_available": c.manpower_available,
        "manpower_mobilized": c.manpower_mobilized,
        "military_quality": round(c.military_quality, 3),
        "logistics_capacity": round(c.logistics_capacity, 3),
        "readiness": round(c.readiness, 3),
        "morale": round(c.morale, 3),
        "treasury_band": magnitude_band(_magnitude_ratio(c.treasury, baselines["treasury"])),
        "income_band": magnitude_band(
            _magnitude_ratio(c.income_per_turn + baselines["treasury"], baselines["treasury"])
        ),
        "food_band": magnitude_band(_magnitude_ratio(c.food_stock, baselines["food_stock"])),
        "industry_band": normalized_band(c.industry),
        "stability_band": normalized_band(c.stability),
        "exhaustion_band": normalized_band(c.war_exhaustion),
        "government_status_text": _gov_status_text(c.government_status),
        "reserve_band": magnitude_band(
            _magnitude_ratio(c.manpower_available, baselines["manpower_available"])
        ),
        "mobilized_band": magnitude_band(
            _magnitude_ratio(c.manpower_mobilized, baselines["manpower_mobilized"])
        ),
        "reputation_band": normalized_band(c.diplomatic_reputation),
        "quality_band": normalized_band(c.military_quality),
        "readiness_band": normalized_band(c.readiness),
        "morale_band": normalized_band(c.morale),
        "logistics_band": normalized_band(min(1.0, c.logistics_capacity / 2.0)),
        "flags": _dashboard_flags(c),
    }

    memories = memory_store.top_for_decision(country_id)

    relations: list[RelationLine] = []
    for other in world.countries.values():
        if other.id == country_id:
            continue
        # v1.23 收尾（§35.5 第 1 条）：出局国不再占用关系表行（也就不再占
        # 提示词预算 §16.2），盘面上不再出现「与已亡国的关系」这种幽灵行。
        if not world.is_country_active(other.id):
            continue
        relations.append(
            RelationLine(
                country_id=other.id,
                country_name=other.name,
                relation=_relation_label(country_id, other.id, world),
                treaty_digest=_treaty_digest(country_id, other.id, world),
                reputation_band=normalized_band(other.diplomatic_reputation),
            )
        )

    wars: list[WarBlock] = []
    for w in world.wars.values():
        if w.status != WarStatus.ACTIVE:
            continue
        if country_id not in w.attackers and country_id not in w.defenders:
            continue
        opponents = (
            list(w.defenders) if country_id in w.attackers else list(w.attackers)
        )
        goal_digest = ", ".join(g.type.value for g in w.war_goals) or "未声明"
        score = w.war_score_by_country.get(country_id, 0.5)
        pressure = _negotiation_pressure(c, score)
        front_lines: list[str] = []
        own_deployed = 0
        front_cells: list[str] = []
        for f in sorted(world.fronts.values(), key=lambda x: x.id):
            if f.war_id != w.id:
                continue
            if (
                country_id not in f.side_a_countries
                and country_id not in f.side_b_countries
            ):
                continue
            troops = int(f.deployment_by_country.get(country_id, 0) or 0)
            own_deployed += troops
            supply = round(float(f.supply_by_country.get(country_id, 0.0) or 0.0), 2)
            entr = round(float(f.entrenchment_by_country.get(country_id, 0.0) or 0.0), 2)
            rdy = round(float(f.readiness_by_country.get(country_id, c.readiness) or 0.0), 2)
            mor = round(float(f.morale_by_country.get(country_id, c.morale) or 0.0), 2)
            front_lines.append(
                f"{f.id}：本国部署 {troops} 人，补给率 {supply}，工事 {entr}，"
                f"战备 {rdy}，士气 {mor}"
            )
            front_cells.extend(getattr(f, "border_cells_a", None) or [])
            front_cells.extend(getattr(f, "border_cells_b", None) or [])
        wars.append(
            WarBlock(
                war_id=w.id,
                opponent_ids=opponents,
                goal_digest=goal_digest,
                front_band="交锢中" if front_lines else "无接壤前线",
                war_score_band=_war_score_band(score),
                negotiation_pressure_band=negotiation_band(pressure),
                front_lines=front_lines,
                own_deployed=own_deployed,
                own_casualties=int(w.total_casualties_by_country.get(country_id, 0) or 0),
                war_score=round(score, 3),
                negotiation_pressure=round(pressure, 3),
                front_cells=sorted(set(front_cells)),
            )
        )

    _all_changes = [x for x in list(changes_last_turn)[:12]]
    # v1.37 修复（比例雷同的反馈信号）：把上回合“投入了多大比例、打成什么结果”
    # 单独拎成一段常驻文本（跟着仪表盘走，不参与 CHANGES 裁剪）。以前模型从未
    # 看到自己上一回合写的 commitment 与它的后果，无法据此调整，
    # 于是每国每回合都停在区间里同一个“安全值”上。
    combat_feedback = [x for x in _all_changes if "commitment=" in x][:3]
    # v1.43 修复（重要数据消失）：本国经济结算行同样单独拎出来跟着仪表盘走，
    # 不再放进会被 render_prompt 的 _prioritize_changes 排到队尾、进而被
    # CHANGES 裁剪逻辑整段吃掉的普通 changes 列表。
    _economic_feedback_keywords = (
        "tax income =", "trade income =", "food: +",
        "military upkeep =", "fiscal crisis (deficit ratio", "suffered famine",
    )
    economic_feedback = [
        x for x in _all_changes
        if any(k in x for k in _economic_feedback_keywords)
    ]
    changes = [
        x for x in _all_changes
        if x not in combat_feedback and x not in economic_feedback
    ]

    commitments: list[str] = []
    for ag in world.agreements.values():
        if ag.active and country_id in ag.parties:
            others = [p for p in ag.parties if p != country_id]
            commitments.append(f"{ag.type.value} 与 {'/'.join(others)}")

    legal_actions = build_legal_actions(country_id, world)

    commitment_ranges = {
        "PROBE": (0.10, 0.25),
        "ASSAULT": (0.20, 0.60),
        "BREAKTHROUGH": (0.50, 0.80),
        # v1.33：MOBILIZE 现在也接受 commitment（含义是征召比例，不是作战烈度），
        # 区间直接读引擎配置，与 action_validator 保持同一事实来源。
        "MOBILIZE": (
            world.military_constants.mobilize_ratio_min,
            world.military_constants.mobilize_ratio_max,
        ),
    }

    return DecisionPackage(
        country_id=country_id,
        turn=_pkg_turn,
        max_turns=world.simulation.max_turns,
        country_name=c.name,
        persona={
            "risk_tolerance": c.persona.risk_tolerance,
            "diplomatic_style": c.persona.diplomatic_style,
            "aggression": c.persona.aggression,
            "honor_commitments": c.persona.honor_commitments,
        },
        # v1.36：世界级开关关掉幕僚建言时，两份清单直接下发空列表，
        # 由 prompt_builder 整段省略（不写“(无)”占位）。注意不能用空列表表达“关”，
        # 因为 Country.advisories 有 min_length=1，且下方 or 会回退到全局默认清单。
        advisories=(
            (list(c.advisories) or list(DEFAULT_ADVISORIES))
            if getattr(world, "advisories_enabled", True)
            else []
        ),
        discouraged_actions=(
            (list(c.discouraged_actions) or list(DEFAULT_DISCOURAGED_ACTIONS))
            if getattr(world, "advisories_enabled", True)
            else []
        ),
        memory_lines=[e.text for e in memories],
        dashboard=dashboard,
        relations=relations,
        wars=wars,
        changes=changes,
        commitments=commitments,
        legal_actions=legal_actions,
        commitment_ranges=commitment_ranges,
        mini_map=_build_mini_map(world),
        combat_feedback=combat_feedback,
        economic_feedback=economic_feedback,
    )


def _gov_status_text(gs: GovernmentStatus) -> str:
    return {
        GovernmentStatus.STABLE: "稳定",
        GovernmentStatus.STRAINED: "紧张",
        GovernmentStatus.CRISIS: "危机",
    }[gs]


def _dashboard_flags(c: Country) -> list[str]:
    flags: list[str] = []
    if c.war_exhaustion > 0.60:
        flags.append("民众厌战情绪上升")
    if c.stability < 0.45:
        flags.append("国内稳定下降")
    if c.food_stock <= 0:
        flags.append("粮食库存告急")
    return flags


def _war_score_band(score: float) -> str:
    if score < 0.40:
        return "劣势"
    if score <= 0.60:
        return "均势"
    return "优势"


def _negotiation_pressure(c: Country, war_score: float) -> float:
    p = 0.50 * c.war_exhaustion + 0.30 * (1 - war_score) + 0.20 * (1 - c.stability)
    # §11.18: use the persisted flag (aligned with engine event-history check)
    if c.government_crisis_ever_triggered:
        p = max(p, 0.85)
    return max(0.0, min(1.0, p))


# ---------------------------------------------------------------- §6.1 纯事实助手
# Commit 3 的 ``court_state_compiler`` 需要复用下列事实计算，但施工文档 §2.1 要求
# 不推倒既有实现。此处只做**薄层公开包装**：零行为变化、零签名漂移，
# 让跨模块调用不必伸手进别人的私有实现（§2.7 模块边界）。
# 更深的抽取（把 compile_decision_package 内联的仪表盘拆出来）故意不做：
# 那会动到 609 条测试的基线。列为痕迹提醒。详见 docs/DECISIONS.md D-27。


def relation_label(observer_id: str, other_id: str, world: WorldState) -> str:
    """返回观察国眼中与另一国的关系标签。

    Args:
        observer_id: 观察国 ID。
        other_id: 对方国 ID。
        world: 世界状态。

    Returns:
        关系标签文本。
    """
    return _relation_label(observer_id, other_id, world)


def treaty_digest(observer_id: str, other_id: str, world: WorldState) -> str:
    """返回两国间生效条约的摘要。

    Args:
        observer_id: 观察国 ID。
        other_id: 对方国 ID。
        world: 世界状态。

    Returns:
        条约摘要文本；无条约时为空串或占位文本。
    """
    return _treaty_digest(observer_id, other_id, world)


def magnitude_ratio(current: int, initial: int) -> float:
    """把当前值对初始值的比例归一为量级系数。

    Args:
        current: 当前值。
        initial: 初始基线值。

    Returns:
        比例系数。
    """
    return _magnitude_ratio(current, initial)


def pruned_attack_targets(country_id: str, world: WorldState) -> list[str]:
    """返回剪枝后的可攻击目标地区 ID 列表。

    Args:
        country_id: 国家 ID。
        world: 世界状态。

    Returns:
        地区 ID 列表，已排序。
    """
    return _pruned_attack_targets(country_id, world)


def war_intent_attack_targets(country_id: str, world: WorldState) -> list[str]:
    """返回具开战意图时的可攻击目标地区 ID 列表。

    Args:
        country_id: 国家 ID。
        world: 世界状态。

    Returns:
        地区 ID 列表，已排序。
    """
    return _war_intent_attack_targets(country_id, world)


def fortifiable_regions(country_id: str, world: WorldState) -> list[str]:
    """返回还能继续修建工事的地区 ID 列表。

    Args:
        country_id: 国家 ID。
        world: 世界状态。

    Returns:
        地区 ID 列表，已排序。
    """
    return _fortifiable_regions(country_id, world)


def own_fronts(country_id: str, world: WorldState) -> list[str]:
    """返回本国参与的战线 ID 列表。

    Args:
        country_id: 国家 ID。
        world: 世界状态。

    Returns:
        战线 ID 列表，已排序。
    """
    return _own_fronts(country_id, world)


def border_regions(country_id: str, world: WorldState) -> list[str]:
    """返回本国的边境地区 ID 列表。

    Args:
        country_id: 国家 ID。
        world: 世界状态。

    Returns:
        地区 ID 列表，已排序。
    """
    return _border_regions(country_id, world)


def diplomatic_targets(country_id: str, world: WorldState) -> list[str]:
    """返回可作为外交对象的国家 ID 列表。

    Args:
        country_id: 国家 ID。
        world: 世界状态。

    Returns:
        国家 ID 列表，已排序。
    """
    return _diplomatic_targets(country_id, world)


def build_mini_map(
    world: WorldState, *, include_war_contacts: bool = True
) -> str | None:
    """构造给模型看的迷你地图文本。

    Args:
        world: 世界状态。
        include_war_contacts: 是否附带交战国接触面坐标。公开地图应传 ``False``；
            领袖/修复链路默认保留既有的完整战略地图。

    Returns:
        迷你地图文本；不适用时为 ``None``。
    """
    return _build_mini_map(world, include_war_contacts=include_war_contacts)


def initial_magnitude_baselines(world: WorldState, country_id: str) -> dict:
    """返回量级归一所用的初始基线字典。

    Args:
        world: 世界状态。
        country_id: 国家 ID。

    Returns:
        基线字典（国库、粮仓、预备人力等）。
    """
    return _initial_magnitude_baselines(world, country_id)


def gov_status_text(gs: GovernmentStatus) -> str:
    """把政府状态枚举转为中文文本。

    Args:
        gs: 政府状态枚举。

    Returns:
        中文状态文本。
    """
    return _gov_status_text(gs)


def dashboard_flags(c: Country) -> list[str]:
    """返回仪表盘告警标语列表。

    Args:
        c: 国家对象。

    Returns:
        告警标语列表，可为空。
    """
    return _dashboard_flags(c)


def war_score_band(score: float) -> str:
    """把战局分数归为优势/均势/劣势三档。

    Args:
        score: 战局分数（0–1）。

    Returns:
        三档之一的中文文本。
    """
    return _war_score_band(score)


def negotiation_pressure(c: Country, war_score: float) -> float:
    """返回谈判压力（厌战 0.50 + 战局劣势 0.30 + 不稳 0.20）。

    Args:
        c: 国家对象。
        war_score: 战局分数（0–1）。

    Returns:
        夹到 [0, 1] 的压力值。
    """
    return _negotiation_pressure(c, war_score)
