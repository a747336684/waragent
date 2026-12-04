#!/usr/bin/env python3
"""§25.4 / §25.7：为旧场景 default_world.yaml 的 24 个 Region 重新拟合六边形格。

背景：首版反向拟合后，cal_cap / cal_1 / cal_2 / dra_2 / fer_2 仅 1~4 格，均值 5.46，
与 §25.4「每个 Region 6~10 格」字面要求不符。本脚本把旧地图重新拟合到区间内：

1. 以现有 hex_center 为拓扑骨架，按因子 SCALE 放大作为新种子，保留原地图的相对方位。
2. 多源轮转 BFS 生长到每区 TARGET 格（严格不超 MAX）。
3. 不足 MIN 的地区从相邻的富余地区「保连通地」偷格，直到全部落入 [MIN, MAX]。
4. 只重写 hex_center / hex_cells 两个字段，neighbors / geometry / 经济字段一律不动，
   并同步写回 backend/app/scenarios/default_world.yaml（§25.7 双副本一致）。
"""
from __future__ import annotations

import re
from collections import deque
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
ROOT_YAML = REPO_ROOT / "scenarios" / "default_world.yaml"
BACKEND_YAML = REPO_ROOT / "backend" / "app" / "scenarios" / "default_world.yaml"

MIN_CELLS = 6
MAX_CELLS = 10
TARGET_CELLS = 7
SCALE = 3

HEX_DIRS = [(1, 0), (1, -1), (0, -1), (-1, 0), (-1, 1), (0, 1)]


def neighbors(cell: tuple[int, int]) -> list[tuple[int, int]]:
    q, r = cell
    return [(q + dq, r + dr) for dq, dr in HEX_DIRS]


def is_connected(cells: set[tuple[int, int]]) -> bool:
    if not cells:
        return False
    start = next(iter(cells))
    seen = {start}
    queue = deque([start])
    while queue:
        cur = queue.popleft()
        for nb in neighbors(cur):
            if nb in cells and nb not in seen:
                seen.add(nb)
                queue.append(nb)
    return len(seen) == len(cells)


def fit(region_ids: list[str], centers: dict[str, tuple[int, int]]) -> dict[str, list[tuple[int, int]]]:
    """多源轮转 BFS + 保连通偷格，返回每个地区的格集合，全部落在 [MIN_CELLS, MAX_CELLS]。"""
    owner: dict[tuple[int, int], str] = {}
    cells: dict[str, set[tuple[int, int]]] = {}
    frontier: dict[str, deque[tuple[int, int]]] = {}

    used_seeds: set[tuple[int, int]] = set()
    for rid in region_ids:
        q, r = centers[rid]
        seed = (q * SCALE, r * SCALE)
        while seed in used_seeds:  # 缩放后仍撞车时向外错位一格
            seed = (seed[0] + 1, seed[1])
        used_seeds.add(seed)
        owner[seed] = rid
        cells[rid] = {seed}
        frontier[rid] = deque([seed])

    # 阶段 1：轮转生长到 TARGET_CELLS，保证各区均衡。
    for _ in range(TARGET_CELLS):
        for rid in region_ids:
            if len(cells[rid]) >= TARGET_CELLS:
                continue
            grown = False
            while frontier[rid] and not grown:
                cur = frontier[rid][0]
                for nb in neighbors(cur):
                    if nb not in owner:
                        owner[nb] = rid
                        cells[rid].add(nb)
                        frontier[rid].append(nb)
                        grown = True
                        break
                if not grown:
                    frontier[rid].popleft()

    # 阶段 2：不足 MIN 的地区从邻区偷格（双方都必须保持连通）。
    for _ in range(200):
        short = [rid for rid in region_ids if len(cells[rid]) < MIN_CELLS]
        if not short:
            break
        for rid in short:
            taken = False
            for cell in sorted(cells[rid]):
                for nb in neighbors(cell):
                    if nb not in owner:
                        owner[nb] = rid
                        cells[rid].add(nb)
                        taken = True
                        break
                if taken:
                    break
            if taken:
                continue
            candidates = []
            for cell in sorted(cells[rid]):
                for nb in neighbors(cell):
                    victim = owner.get(nb)
                    if victim and victim != rid and len(cells[victim]) > MIN_CELLS:
                        rest = cells[victim] - {nb}
                        if is_connected(rest) and is_connected(cells[rid] | {nb}):
                            candidates.append((len(cells[victim]), victim, nb))
            if not candidates:
                continue
            candidates.sort(key=lambda x: (-x[0], x[1], x[2]))
            _, victim, nb = candidates[0]
            cells[victim].discard(nb)
            cells[rid].add(nb)
            owner[nb] = rid

    for rid in region_ids:
        size = len(cells[rid])
        if not (MIN_CELLS <= size <= MAX_CELLS):
            raise SystemExit(f"拟合失败：{rid} 得到 {size} 格，不在 {MIN_CELLS}~{MAX_CELLS}")
        if not is_connected(cells[rid]):
            raise SystemExit(f"拟合失败：{rid} 不连通")

    return {rid: sorted(cells[rid]) for rid in region_ids}


def centroid_cell(cells: list[tuple[int, int]]) -> tuple[int, int]:
    cq = sum(c[0] for c in cells) / len(cells)
    cr = sum(c[1] for c in cells) / len(cells)
    return min(cells, key=lambda c: (c[0] - cq) ** 2 + (c[1] - cr) ** 2)


def rewrite_yaml(text: str, fitted: dict[str, list[tuple[int, int]]]) -> str:
    """只替换每个 region 块里的 hex_center / hex_cells，其余文本逐字保留。"""
    for rid, cells in fitted.items():
        center = centroid_cell(cells)
        block = f"  hex_center: [{center[0]}, {center[1]}]\n  hex_cells:\n"
        block += "".join(f"  - [{q}, {r}]\n" for q, r in cells)
        pattern = re.compile(
            r"(- id: " + re.escape(rid) + r"\n(?:.*\n)*?)"
            r"  hex_center: \[[^\]]*\]\n  hex_cells:\n(?:  - \[[^\]]*\]\n)+",
        )
        new_text, count = pattern.subn(lambda m: m.group(1) + block, text, count=1)
        if count != 1:
            raise SystemExit(f"未能定位地区 {rid} 的 hex 字段块")
        text = new_text
    return text


def main() -> None:
    text = ROOT_YAML.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    region_ids = [r["id"] for r in data["regions"]]
    centers = {r["id"]: tuple(r["hex_center"]) for r in data["regions"]}

    fitted = fit(region_ids, centers)
    out = rewrite_yaml(text, fitted)

    ROOT_YAML.write_text(out, encoding="utf-8")
    BACKEND_YAML.write_text(out, encoding="utf-8")

    sizes = [len(v) for v in fitted.values()]
    print(f"已拟合 {len(sizes)} 个地区：min={min(sizes)} max={max(sizes)} mean={sum(sizes) / len(sizes):.2f}")
    print(f"已同步写入：{ROOT_YAML} 与 {BACKEND_YAML}")


if __name__ == "__main__":
    main()
