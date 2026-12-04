/**
 * §25.4：把一个国家的六边形领土切分为若干个 **严格 6~10 格、且自身连通** 的 Region。
 *
 * 为什么需要这个模块：
 * 首版的做法是“Region 数固定（被 regionsPerCountryMax 卡死）+ 只迁移边界格”，
 * 一个国家抢到 60 格、regionsPerCountryMax = 4 时数学上只能是 15 格/Region，
 * 怎么搬格子都补不平（实测 121 个 Region 中 51 个越界）。
 * 本模块改为 **Region 数由面积决定**：面积大就多切几块（拆分），面积小就少切几块（合并），
 * 从而从数学上保证区间可达。
 *
 * 可行性条件：面积 area 能被切成 k 块 6~10 格 ⇔ ceil(area/10) <= k <= floor(area/6)。
 * 在 area >= 12 时总有解；不可行的面积只有 1~5 和 11（由上层生长阶段修正掉）。
 */

export const MIN_CELLS_PER_REGION = 6
export const MAX_CELLS_PER_REGION = 10
export const AVG_CELLS_PER_REGION = 8

const HEX_DIRS: Array<[number, number]> = [
	[1, 0],
	[1, -1],
	[0, -1],
	[-1, 0],
	[-1, 1],
	[0, 1],
]

/** 与 hexLayout.axialKey 一致的 "q,r" 字符串键邻居。 */
export function neighborKeys(key: string): string[] {
	const [q, r] = key.split(",").map(Number) as [number, number]
	return HEX_DIRS.map(([dq, dr]) => `${q + dq},${r + dr}`)
}

/** 集合是否为单一连通块。 */
export function isConnectedSet(cells: Set<string>): boolean {
	if (cells.size === 0) return false
	const start = cells.values().next().value as string
	const seen = new Set<string>([start])
	const stack = [start]
	while (stack.length > 0) {
		const cur = stack.pop()!
		for (const n of neighborKeys(cur)) {
			if (cells.has(n) && !seen.has(n)) {
				seen.add(n)
				stack.push(n)
			}
		}
	}
	return seen.size === cells.size
}

/** 拆分为若干连通分量。 */
export function connectedComponents(cells: Set<string>): Array<Set<string>> {
	const remaining = new Set(cells)
	const comps: Array<Set<string>> = []
	while (remaining.size > 0) {
		const start = remaining.values().next().value as string
		const comp = new Set<string>([start])
		const stack = [start]
		remaining.delete(start)
		while (stack.length > 0) {
			const cur = stack.pop()!
			for (const n of neighborKeys(cur)) {
				if (remaining.has(n)) {
					remaining.delete(n)
					comp.add(n)
					stack.push(n)
				}
			}
		}
		comps.push(comp)
	}
	return comps.sort((a, b) => b.size - a.size)
}

/** 面积是否能被切成若干个 6~10 格的块。 */
export function isFeasibleArea(area: number): boolean {
	if (area < MIN_CELLS_PER_REGION) return false
	return Math.ceil(area / MAX_CELLS_PER_REGION) <= Math.floor(area / MIN_CELLS_PER_REGION)
}

/** 面积 -> 合法的 Region 数候选（按“接近 area/8”排序）。 */
export function regionCountCandidates(area: number): number[] {
	const lo = Math.ceil(area / MAX_CELLS_PER_REGION)
	const hi = Math.floor(area / MIN_CELLS_PER_REGION)
	const out: number[] = []
	for (let k = lo; k <= hi; k += 1) out.push(k)
	const ideal = area / AVG_CELLS_PER_REGION
	return out.sort((a, b) => Math.abs(a - ideal) - Math.abs(b - ideal) || a - b)
}

/** 把 area 平均分为 k 份，每份均在 [floor(area/k), ceil(area/k)] ⊆ [6, 10]。 */
export function targetSizesFor(area: number, k: number): number[] {
	const base = Math.floor(area / k)
	const remainder = area - base * k
	const sizes = Array.from({ length: k }, (_, i) => (i < remainder ? base + 1 : base))
	for (const s of sizes) {
		if (s < MIN_CELLS_PER_REGION || s > MAX_CELLS_PER_REGION) {
			throw new Error(`切分尺寸 ${s} 越界（area=${area}, k=${k}）`)
		}
	}
	return sizes
}

/**
 * 从 remaining 中“听一块”大小为 size 的连通块，并尽量保证剩余部分仍然连通。
 * 策略：从度数最低的边缘格起手（先启“半岛”，不容易把剩余切碎），
 * 每次优先选“移除后剩余仍连通”的候选格，其次选在剩余里度数最低者，最后字典序兑子保证确定性。
 */
function growPiece(remaining: Set<string>, size: number, rng: () => number): Set<string> | null {
	if (remaining.size < size) return null
	const degreeIn = (cell: string, pool: Set<string>) =>
		neighborKeys(cell).filter((n) => pool.has(n)).length

	const sorted = [...remaining].sort()
	let minDeg = Infinity
	let startCandidates: string[] = []
	for (const cell of sorted) {
		const d = degreeIn(cell, remaining)
		if (d < minDeg) {
			minDeg = d
			startCandidates = [cell]
		} else if (d === minDeg) {
			startCandidates.push(cell)
		}
	}
	const start = startCandidates[Math.floor(rng() * startCandidates.length)] ?? startCandidates[0]!

	const piece = new Set<string>([start])
	const pool = new Set(remaining)
	pool.delete(start)

	while (piece.size < size) {
		const frontier = new Set<string>()
		for (const cell of piece) {
			for (const n of neighborKeys(cell)) if (pool.has(n)) frontier.add(n)
		}
		if (frontier.size === 0) return null

		const candidates = [...frontier].sort()
		const safe = candidates.filter((c) => {
			const rest = new Set(pool)
			rest.delete(c)
			return rest.size === 0 || isConnectedSet(rest)
		})
		const usable = safe.length > 0 ? safe : candidates
		usable.sort((a, b) => degreeIn(a, pool) - degreeIn(b, pool) || (a < b ? -1 : 1))
		const pick = usable[0]!
		piece.add(pick)
		pool.delete(pick)
	}

	return piece
}

function carveOnce(all: Set<string>, sizes: number[], rng: () => number): Array<Set<string>> | null {
	const remaining = new Set(all)
	const pieces: Array<Set<string>> = []
	for (let i = 0; i < sizes.length; i += 1) {
		const size = sizes[i]!
		if (i === sizes.length - 1) {
			// 最后一块直接收下剩余，必须恰好是 size 且连通。
			if (remaining.size !== size || !isConnectedSet(remaining)) return null
			pieces.push(new Set(remaining))
			remaining.clear()
			break
		}
		const piece = growPiece(remaining, size, rng)
		if (!piece) return null
		for (const c of piece) remaining.delete(c)
		// 剩余被切成多块就放弃本次尝试（上层会换一个顺序/种子重试）。
		if (remaining.size > 0 && !isConnectedSet(remaining)) return null
		pieces.push(piece)
	}
	return pieces
}

/**
 * 把一个国家的领土切分为若干个 6~10 格的连通 Region。
 *
 * @param cells 该国全部格的 "q,r" 键（应为连通块）。
 * @param rng 确定性随机源（与场景 seed 同源，保证快照可复现）。
 * @param options.preferredRegionCount 用户设定的 Region 数偏好，仅当它在可行区间内时采纳。
 * @returns regions：每个 Region 的格键数组；dropped：为达成可行面积而舍弃的边缘格（交回无主）。
 */
export function partitionCountryCells(
	cells: string[],
	rng: () => number,
	options: { preferredRegionCount?: number; attempts?: number } = {},
): { regions: string[][]; dropped: string[] } {
	const attempts = options.attempts ?? 60
	const working = new Set(cells)
	const dropped: string[] = []

	// 1) 修剪到可行面积（典型为 11 格 -> 10 格），只吐“移除后仍连通”的边缘格。
	let guard = 0
	while (!isFeasibleArea(working.size) && working.size > MIN_CELLS_PER_REGION && guard < 20) {
		guard += 1
		const victim = [...working].sort().find((cell) => {
			const rest = new Set(working)
			rest.delete(cell)
			return isConnectedSet(rest)
		})
		if (!victim) break
		working.delete(victim)
		dropped.push(victim)
	}

	const area = working.size
	if (!isFeasibleArea(area)) {
		throw new Error(`无法切分：面积 ${area} 不支持 6~10 格/Region（需要上层生长阶段先修正面积）`)
	}

	// 2) 候选 Region 数：优先用户偏好值，否则按接近 area/8 排序。
	const candidates = regionCountCandidates(area)
	const preferred = options.preferredRegionCount
	const orderedCounts =
		preferred && candidates.includes(preferred)
			? [preferred, ...candidates.filter((k) => k !== preferred)]
			: candidates

	// 3) 尝试切分：每个 k 多次重试，并轮换尺寸顺序（先切大块/先切小块的成功率不同）。
	for (const k of orderedCounts) {
		const baseSizes = targetSizesFor(area, k)
		for (let attempt = 0; attempt < attempts; attempt += 1) {
			const sizes = [...baseSizes]
			if (attempt % 2 === 1) sizes.reverse()
			const rotate = attempt % Math.max(1, sizes.length)
			const rotated = [...sizes.slice(rotate), ...sizes.slice(0, rotate)]
			const pieces = carveOnce(working, rotated, rng)
			if (pieces) {
				return { regions: pieces.map((p) => [...p].sort()), dropped }
			}
		}
	}

	throw new Error(`切分失败：${area} 格的领土在 ${attempts} 次尝试内未找到 6~10 格的合法划分`)
}

/** 产物自检：任何越界都直接报错，避免再次把越界快照写盘。 */
export function assertRegionCellBounds(counts: number[], label: string): void {
	const bad = counts.filter((c) => c < MIN_CELLS_PER_REGION || c > MAX_CELLS_PER_REGION)
	if (bad.length > 0) {
		throw new Error(
			`${label}：${bad.length}/${counts.length} 个 Region 的格数超出 ${MIN_CELLS_PER_REGION}~${MAX_CELLS_PER_REGION}（${bad.join(", ")}）`,
		)
	}
}
