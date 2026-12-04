/**
 * 六边形轴向坐标数学工具（施工规格 §25.1）。
 *
 * 纯函数，只做坐标系换算与拓扑计算，不包含任何游戏规则或业务数值。
 * 采用「尖顶（pointy-top）」六边形 + 轴向坐标 (q, r)，与常见六边形网格资料一致。
 */

export type Axial = { q: number; r: number }

const SQRT3 = Math.sqrt(3)

/** 轴向坐标 -> 像素中心点（size 为六边形外接圆半径）。 */
export function hexToPixel(q: number, r: number, size: number): [number, number] {
	const x = size * (SQRT3 * q + (SQRT3 / 2) * r)
	const y = size * (1.5 * r)
	return [x, y]
}

/** 六边形六个顶点（顺时针），供 SVG polygon 渲染使用。 */
export function hexCorners(q: number, r: number, size: number): Array<[number, number]> {
	const [cx, cy] = hexToPixel(q, r, size)
	const corners: Array<[number, number]> = []
	for (let i = 0; i < 6; i += 1) {
		const angle = (Math.PI / 180) * (60 * i - 30)
		corners.push([cx + size * Math.cos(angle), cy + size * Math.sin(angle)])
	}
	return corners
}

const AXIAL_DIRECTIONS: Axial[] = [
	{ q: 1, r: 0 },
	{ q: 1, r: -1 },
	{ q: 0, r: -1 },
	{ q: -1, r: 0 },
	{ q: -1, r: 1 },
	{ q: 0, r: 1 },
]

/** 六个相邻格子的轴向坐标。 */
export function hexNeighbors(q: number, r: number): Axial[] {
	return AXIAL_DIRECTIONS.map((d) => ({ q: q + d.q, r: r + d.r }))
}

/** 以 center 为中心、半径 radius（含）以内的全部六边形格（六边形网格「六边形范围」标准算法）。 */
export function hexesInRadius(center: Axial, radius: number): Axial[] {
	const results: Axial[] = []
	for (let dq = -radius; dq <= radius; dq += 1) {
		const rMin = Math.max(-radius, -dq - radius)
		const rMax = Math.min(radius, -dq + radius)
		for (let dr = rMin; dr <= rMax; dr += 1) {
			results.push({ q: center.q + dq, r: center.r + dr })
		}
	}
	return results
}

/** 轴向坐标 -> Map/Set 可用的字符串 key。 */
export function axialKey(q: number, r: number): string {
	return `${q},${r}`
}

/** 反解 axialKey 生成的字符串 key。 */
export function parseAxialKey(key: string): Axial {
	const [q, r] = key.split(",").map(Number)
	return { q, r }
}
