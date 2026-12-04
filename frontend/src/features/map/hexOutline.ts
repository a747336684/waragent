/**
 * 六边形簇的“外轮廓”计算（纯函数，无业务数值）。
 *
 * 用途：把一组六边形格子合并成一条只画外沿的 SVG path，用于绘制国界、地区界、
 * 前线高亮与选中描边。这样描边严格贴合六边形形状，不会出现按包围盒画出的方框。
 *
 * 与 hexLayout.hexCorners 的角点顺序严格对应：
 * corners[i] -> corners[i+1] 这条边，正对轴向邻居 EDGE_DIRECTIONS[i]。
 * 若某个方向上的邻居也在同一簇内，这条边是内部边，不绘制。
 */

import { hexCorners } from "./hexLayout"

/** 第 i 条边（corners[i] -> corners[i+1]）所正对的轴向邻居方向。 */
const EDGE_DIRECTIONS: Array<[number, number]> = [
	[1, 0],
	[0, 1],
	[-1, 1],
	[-1, 0],
	[0, -1],
	[1, -1],
]

export type Cell = [number, number]
export type Segment = [[number, number], [number, number]]

export function cellKey(q: number, r: number): string {
	return `${q},${r}`
}

/** 该六边形簇的全部外沿线段（内部相邻边被剔除）。 */
export function boundarySegments(cells: Cell[], size: number): Segment[] {
	const present = new Set(cells.map(([q, r]) => cellKey(q, r)))
	const segments: Segment[] = []
	for (const [q, r] of cells) {
		const corners = hexCorners(q, r, size)
		for (let i = 0; i < 6; i += 1) {
			const dir = EDGE_DIRECTIONS[i]!
			if (present.has(cellKey(q + dir[0], r + dir[1]))) continue
			segments.push([corners[i]!, corners[(i + 1) % 6]!])
		}
	}
	return segments
}

function round(value: number): string {
	return (Math.round(value * 1000) / 1000).toString()
}

/** 外轮廓的 SVG path（多段 M/L，天然支持飞地与孔洞）。 */
export function boundaryPath(cells: Cell[], size: number): string {
	return boundarySegments(cells, size)
		.map(([a, b]) => `M${round(a[0])},${round(a[1])}L${round(b[0])},${round(b[1])}`)
		.join("")
}

/** 把若干地区的格子合并成一个簇（用于国界：同一国家的所有地区连成一片）。 */
export function mergeCells(groups: Array<Cell[] | undefined>): Cell[] {
	const seen = new Set<string>()
	const merged: Cell[] = []
	for (const group of groups) {
		if (!group) continue
		for (const [q, r] of group) {
			const key = cellKey(q, r)
			if (seen.has(key)) continue
			seen.add(key)
			merged.push([q, r])
		}
	}
	return merged
}
