/**
 * v1.1 升级：六边形地形与国家生长系统（施工规格 §25.2–§25.6）。
 *
 * 世界生成的唯一入口（v1.26 起旧版网格生成器已删除），复用 scenarioBuilder.ts 导出的
 * makeRng / clamp01 / COUNTRY_PRESETS / ADVISORIES / DISCOURAGED_ACTIONS / ENGINE_CONSTANTS / clampBuilderParams。
 *
 * 输出：一份完整、合法的场景对象（snake_case），region 带 hex_center / hex_cells / border_features，
 * 并声明 hex_warfare: true。
 *
 * §25.2 多源加权 BFS：每国 1 个种子六边形（首都），随机 growth_weight ∈ [0.5, 2.0]，
 * 用“边权重 = 1/weight”的 Dijkstra 近似实现加权边界仲裁（权重高者先到达更远格子）。
 * §25.3 世界规模换算：先算出各国目标面积（Region 数 × 8 格），再反演六边形网格半径。
 * §25.4 聚合：每国领土由 hexPartition.partitionCountryCells 切分，**Region 数按面积动态增减**
 *        （超额拆分、不足合并），硬保证每个 Region 6~10 格；地形取多数决。
 *        首版只做边界格迁移、Region 数被 regionsPerCountryMax 卡死，导致 42% 的 Region 越界，本版修复。
 * §25.5 边界特征：相邻 Region 地形组合推导文案标签（山地屏障 / 海岸走廊）。
 */
import { axialKey, hexCorners, hexNeighbors, parseAxialKey, type Axial } from "../map/hexLayout"
import {
	AVG_CELLS_PER_REGION,
	MAX_CELLS_PER_REGION,
	MIN_CELLS_PER_REGION,
	assertRegionCellBounds,
	connectedComponents,
	isConnectedSet,
	isFeasibleArea,
	neighborKeys,
	partitionCountryCells,
} from "./hexPartition"
import {
	ADVISORIES,
	COUNTRY_PRESETS,
	DISCOURAGED_ACTIONS,
	ENGINE_CONSTANTS,
	TERRAINS,
	clamp01,
	clampBuilderParams,
	makeRng,
	type WorldBuilderParams,
} from "./scenarioBuilder"
import { generateWorldMask, hexDistance } from "./worldMask"
import { applyV2FeatureFlagsToGeneratedScenario } from "./versionFeatures"

/** 六边形外接圆像素半径，仅用于推导兼容旧版多边形渲染的 geometry。 */
const HEX_SIZE = 18

export { AVG_CELLS_PER_REGION, MAX_CELLS_PER_REGION, MIN_CELLS_PER_REGION }

function randInt(rng: () => number, min: number, max: number): number {
	if (max <= min) return min
	return min + Math.floor(rng() * (max - min + 1))
}
function randFloat(rng: () => number, min: number, max: number): number {
	if (max <= min) return min
	return min + rng() * (max - min)
}

/**
 * §25.5：相邻地区地形组合 -> 边界特征标签（仅用于文案，不改 §8.6 地形系数表）。
 */
function borderFeaturesFor(terrainA: string, terrainB: string): string[] {
	const feats: string[] = []
	if (terrainA === "MOUNTAINS" && terrainB === "MOUNTAINS") feats.push("山地屏障")
	if (terrainA === "COASTAL" || terrainB === "COASTAL") feats.push("海岸走廊")
	if (terrainA === "FOREST" && terrainB === "FOREST") feats.push("密林屏障")
	if (terrainA === "HILLS" && terrainB === "HILLS") feats.push("丘陵屏障")
	if (terrainA === "PLAINS" && terrainB === "PLAINS") feats.push("平原走廊")
	if (terrainA === "URBAN" && terrainB === "URBAN") feats.push("城市连绵带")
	return feats
}

/** Andrew monotone chain 凸包，仅用于把六边形集合转换为与旧版 geometry 兼容的凸多边形顶点列表。 */
function convexHull(points: Array<[number, number]>): Array<[number, number]> {
	const uniq = [...new Map(points.map((p) => [`${p[0].toFixed(2)},${p[1].toFixed(2)}`, p])).values()]
	if (uniq.length < 3) return uniq
	const pts = [...uniq].sort((a, b) => (a[0] === b[0] ? a[1] - b[1] : a[0] - b[0]))
	const cross = (o: [number, number], a: [number, number], b: [number, number]) =>
		(a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
	const lower: Array<[number, number]> = []
	for (const p of pts) {
		while (lower.length >= 2 && cross(lower[lower.length - 2]!, lower[lower.length - 1]!, p) <= 0) lower.pop()
		lower.push(p)
	}
	const upper: Array<[number, number]> = []
	for (let i = pts.length - 1; i >= 0; i -= 1) {
		const p = pts[i]!
		while (upper.length >= 2 && cross(upper[upper.length - 2]!, upper[upper.length - 1]!, p) <= 0) upper.pop()
		upper.push(p)
	}
	upper.pop()
	lower.pop()
	const hull = lower.concat(upper)
	return hull.length >= 3 ? hull : pts
}

/**
 * 只保留含首都的最大连通块，把飞地交回无主集合（上层会让邻国尝试吸收）。
 */
function keepCapitalComponent(cells: Set<string>, capitalKey: string, freed: Set<string>): Set<string> {
	if (isConnectedSet(cells)) return cells
	const comps = connectedComponents(cells)
	const keep = comps.find((c) => c.has(capitalKey)) ?? comps[0]!
	for (const comp of comps) {
		if (comp === keep) continue
		for (const c of comp) freed.add(c)
	}
	return keep
}

/**
 * 地区邻接图是否全连通。
 * v1.29 把世界外形做得非常碎之后，偶尔会有一小片陆地只靠一条被峭湾切断的地峡相连，
 * 生长完毕后就变成一块永远打不到的飞地——那会直接退化成“躺赢攒钱”，必须判死重抽。
 */
function regionGraphConnected(regions: Array<Record<string, unknown>>): boolean {
	if (regions.length === 0) return false
	const byId = new Map(regions.map((r) => [r.id as string, r.neighbors as string[]]))
	const start = regions[0]!.id as string
	const seen = new Set<string>([start])
	const stack = [start]
	while (stack.length > 0) {
		const cur = stack.pop()!
		for (const n of byId.get(cur) ?? []) {
			if (!seen.has(n)) {
				seen.add(n)
				stack.push(n)
			}
		}
	}
	return seen.size === regions.length
}

/**
 * 生成一份基于六边形国家生长系统的场景对象（§25.2–§25.6）。
 *
 * v1.29：世界外形变成高度不规则后，个别种子会长出“细长蛇形领土切不出 6~10 格 Region”
 * 或“地区邻接图被海切成两半”的地图。这里不降低不规则度，而是换一批噪声重抽（确定性：
 * 同种子总从 attempt=0 开始，所以同种子仍然总是同一张地图）。
 */
export function buildHexScenario(input: WorldBuilderParams): Record<string, unknown> {
	let last: Record<string, unknown> | null = null
	let lastError: unknown = null
	for (let attempt = 0; attempt < 12; attempt += 1) {
		try {
			const scenario = buildHexScenarioOnce(input, attempt)
			last = scenario
			if (regionGraphConnected(scenario.regions as Array<Record<string, unknown>>)) return scenario
		} catch (err) {
			lastError = err
		}
	}
	if (last) return last
	throw lastError instanceof Error ? lastError : new Error("世界生成失败")
}

function buildHexScenarioOnce(input: WorldBuilderParams, attempt: number): Record<string, unknown> {
	const p = clampBuilderParams(input)
	const rng = makeRng(p.seed + attempt * 7919)

	const countryCount = randInt(rng, p.countryCountMin, p.countryCountMax)
	const regionsPerCountryTarget = randInt(rng, p.regionsPerCountryMin, p.regionsPerCountryMax)
	// v1.37 修复：仍抽一次世界级基调，仅为保持“同种子同地图”的随机流不变；
	// 人格数值不再从它推导，而是逐国在各自的区间条内独立取值。
	void randFloat(rng, p.aggressionMin, p.aggressionMax)

	// §25.2：每国随机 growth_weight ∈ [0.5, 2.0]，权重越高扩张越快 / 地区越多。
	const growthWeights = Array.from({ length: countryCount }, () => randFloat(rng, 0.5, 2.0))

	// §25.3 + §25.4：先把「目标 Region 数」换算为「目标面积」（× 8 格/Region），再用总面积反演网格半径。
	// 这样各国实际抢到的格数从一开始就与其 Region 数匹配，不会出现“60 格只能分 4 个 Region”的死局。
	const areaCaps = growthWeights.map((w) => {
		const wNorm = (w - 0.5) / 1.5 // 0..1
		const regionsForCountry = Math.round(
			p.regionsPerCountryMin + wNorm * (p.regionsPerCountryMax - p.regionsPerCountryMin),
		)
		const clampedRegions = Math.max(p.regionsPerCountryMin, Math.min(p.regionsPerCountryMax, regionsForCountry))
		return Math.max(MIN_CELLS_PER_REGION, clampedRegions * AVG_CELLS_PER_REGION)
	})
	const targetTotalCells = areaCaps.reduce((sum, a) => sum + a, 0)
	// v1.28：世界不再是填满的正六边形。worldMask 按用户选的外形风格与陆地占比裁出一块
	// 任意轮廓的**单一连通**陆地，并保证格数不少于各国面积预算之和；
	// 其余环节（生长 / 切区 / 邻接 / 后端网格 / 提示词缩略图）本来就只认格子集合，无需改动。
	const mask = generateWorldMask({
		rng,
		targetCells: targetTotalCells,
		shape: p.worldShape,
		fillRatio: p.landFillRatio,
	})
	const allHexes = mask.cells.map((k) => parseAxialKey(k))
	const hexTerrain = new Map<string, (typeof TERRAINS)[number]>()
	for (const h of allHexes) {
		hexTerrain.set(axialKey(h.q, h.r), TERRAINS[Math.floor(rng() * TERRAINS.length)]!)
	}

	// §25.2 / v1.28：每国 1 个种子六边形（首都）。旧版沿圆周均匀取方位再吸附最近格，
	// 但世界变成任意形状后圆周上很可能是海，会把多个国家吸附到同一片海岸。
	// 改为**最远点采样**：首个种子随机，之后每个种子选「离已有种子最远」的陆地格，
	// 既不依赖外形是否规则，又能把各国均匀撒到大陆的不同角落。
	const seeds: Axial[] = []
	const usedSeedKeys = new Set<string>()
	for (let c = 0; c < countryCount; c += 1) {
		let picked: Axial
		if (seeds.length === 0) {
			picked = allHexes[Math.floor(rng() * allHexes.length)]!
		} else {
			const ranked = allHexes
				.filter((h) => !usedSeedKeys.has(axialKey(h.q, h.r)))
				.map((h) => ({ h, d: Math.min(...seeds.map((sd) => hexDistance(sd, h))) }))
				.sort((a, b) => b.d - a.d || (axialKey(a.h.q, a.h.r) < axialKey(b.h.q, b.h.r) ? -1 : 1))
			// 在最远的几个候选里随机一个，避免同一张地图的首都布局永远完全对称。
			const pool = ranked.slice(0, Math.max(1, Math.min(3, ranked.length)))
			picked = pool[Math.floor(rng() * pool.length)]!.h
		}
		usedSeedKeys.add(axialKey(picked.q, picked.r))
		seeds.push(picked)
	}

	// ---------------------------------------------------------------- 领土生长
	const owner = new Map<string, number>()
	const ownedCells: Array<Set<string>> = Array.from({ length: countryCount }, () => new Set<string>())
	for (let c = 0; c < countryCount; c += 1) {
		const key = axialKey(seeds[c]!.q, seeds[c]!.r)
		owner.set(key, c)
		ownedCells[c]!.add(key)
	}

	const claimableNeighbors = (c: number): string[] => {
		const out = new Set<string>()
		for (const cell of ownedCells[c]!) {
			for (const n of neighborKeys(cell)) {
				if (hexTerrain.has(n) && !owner.has(n)) out.add(n)
			}
		}
		return [...out].sort()
	}

	// 阶段 1（下界保底）：轮转让每个国家先拿满 MIN_CELLS_PER_REGION 格，
	// 从根源上避免出现“某国只抢到 1~5 格”而无法构成合法 Region 的情况。
	for (let step = 1; step < MIN_CELLS_PER_REGION; step += 1) {
		for (let c = 0; c < countryCount; c += 1) {
			if (ownedCells[c]!.size >= MIN_CELLS_PER_REGION) continue
			const candidates = claimableNeighbors(c)
			if (candidates.length === 0) continue
			const pick = candidates[Math.floor(rng() * candidates.length)] ?? candidates[0]!
			owner.set(pick, c)
			ownedCells[c]!.add(pick)
		}
	}

	// 阶段 2（§25.2 加权生长）：边权重 = 1/growth_weight 的多源 Dijkstra，先到先得，各国止于自己的面积上限。
	type QueueItem = { key: string; c: number; cost: number }
	const queue: QueueItem[] = []
	for (let c = 0; c < countryCount; c += 1) {
		for (const cell of ownedCells[c]!) queue.push({ key: cell, c, cost: 0 })
	}
	while (queue.length > 0) {
		queue.sort((a, b) => a.cost - b.cost || (a.key < b.key ? -1 : 1))
		const cur = queue.shift()!
		if (ownedCells[cur.c]!.size >= areaCaps[cur.c]!) continue
		const { q, r } = parseAxialKey(cur.key)
		for (const n of hexNeighbors(q, r)) {
			if (ownedCells[cur.c]!.size >= areaCaps[cur.c]!) break
			const nKey = axialKey(n.q, n.r)
			if (!hexTerrain.has(nKey) || owner.has(nKey)) continue
			owner.set(nKey, cur.c)
			ownedCells[cur.c]!.add(nKey)
			queue.push({ key: nKey, c: cur.c, cost: cur.cost + 1 / growthWeights[cur.c]! })
		}
	}

	// 阶段 3：残留的无主格尽量被相邻国家吸收（上限放宽到 regionsPerCountryMax × 10 格），避免地图出现碎洞。
	const absorbCap = p.regionsPerCountryMax * MAX_CELLS_PER_REGION
	let absorbed = true
	while (absorbed) {
		absorbed = false
		for (let c = 0; c < countryCount; c += 1) {
			if (ownedCells[c]!.size >= absorbCap) continue
			const candidates = claimableNeighbors(c)
			if (candidates.length === 0) continue
			const pick = candidates[0]!
			owner.set(pick, c)
			ownedCells[c]!.add(pick)
			absorbed = true
		}
	}

	// 阶段 4（§25.4 可行性修正）：保证每国领土连通，且面积可被切成若干 6~10 格的 Region（面积 ≠ 1~5, 11）。
	const freed = new Set<string>()
	for (let c = 0; c < countryCount; c += 1) {
		const capitalKey = axialKey(seeds[c]!.q, seeds[c]!.r)
		ownedCells[c] = keepCapitalComponent(ownedCells[c]!, capitalKey, freed)
	}
	for (const cell of freed) owner.delete(cell)
	// 面积不可行（典型为 11）：优先向无主格扩一格变 12，否则吐出一个不破坏连通性的边缘格变 10。
	for (let c = 0; c < countryCount; c += 1) {
		const capitalKey = axialKey(seeds[c]!.q, seeds[c]!.r)
		let guard = 0
		while (!isFeasibleArea(ownedCells[c]!.size) && guard < 20) {
			guard += 1
			const grow = claimableNeighbors(c)
			if (grow.length > 0) {
				owner.set(grow[0]!, c)
				ownedCells[c]!.add(grow[0]!)
				continue
			}
			const victim = [...ownedCells[c]!].sort().find((cell) => {
				if (cell === capitalKey) return false
				const rest = new Set(ownedCells[c]!)
				rest.delete(cell)
				return isConnectedSet(rest)
			})
			if (!victim) break
			ownedCells[c]!.delete(victim)
			owner.delete(victim)
		}
	}

	// ---------------------------------------------------------------- 分区与场景组装
	const countries: Array<Record<string, unknown>> = []
	const regions: Array<Record<string, unknown>> = []
	const regionOfHex = new Map<string, string>()

	for (let c = 0; c < countryCount; c += 1) {
		const preset = COUNTRY_PRESETS[c % COUNTRY_PRESETS.length]!
		const capitalKey = axialKey(seeds[c]!.q, seeds[c]!.r)
		const wNorm = (growthWeights[c]! - 0.5) / 1.5 // 0..1

		// §25.4：Region 数完全由面积决定（超额拆分、不足合并），用户的 regionsPerCountry 仅作为偏好值。
		const preferredRegionCount = Math.max(
			p.regionsPerCountryMin,
			Math.min(
				p.regionsPerCountryMax,
				Math.round(p.regionsPerCountryMin + wNorm * (p.regionsPerCountryMax - p.regionsPerCountryMin)),
			),
		)
		const { regions: cellGroups, dropped } = partitionCountryCells([...ownedCells[c]!].sort(), rng, {
			preferredRegionCount,
		})
		for (const cell of dropped) {
			ownedCells[c]!.delete(cell)
			owner.delete(cell)
		}

		// 首都所在分区排在第一位，保证 capital_region_id 稳定且可读。
		const capitalIdx = cellGroups.findIndex((g) => g.includes(capitalKey))
		const orderedGroups =
			capitalIdx > 0 ? [cellGroups[capitalIdx]!, ...cellGroups.filter((_, i) => i !== capitalIdx)] : cellGroups
		let capitalRegionId = `${preset.id}_r1`

		orderedGroups.forEach((cellKeys, idx) => {
			const isCapital = idx === 0 && cellKeys.includes(capitalKey)
			const regionId = `${preset.id}_r${idx + 1}`
			if (isCapital) capitalRegionId = regionId
			const cellsOfRegion = cellKeys.map((k) => parseAxialKey(k))
			for (const k of cellKeys) regionOfHex.set(k, regionId)

			// §25.4：Region.terrain = 聚簇的优势地形（多数决）。
			const terrainCounts = new Map<string, number>()
			for (const k of cellKeys) {
				const t = hexTerrain.get(k)!
				terrainCounts.set(t, (terrainCounts.get(t) ?? 0) + 1)
			}
			const terrain = isCapital
				? "URBAN"
				: [...terrainCounts.entries()].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1))[0]![0]

			// hex_center：区内质心最近格。
			const cq = cellsOfRegion.reduce((sum, h) => sum + h.q, 0) / cellsOfRegion.length
			const cr = cellsOfRegion.reduce((sum, h) => sum + h.r, 0) / cellsOfRegion.length
			let centerHex = cellsOfRegion[0]!
			let bestD = Infinity
			for (const h of cellsOfRegion) {
				const d = (h.q - cq) ** 2 + (h.r - cr) ** 2
				if (d < bestD) {
					bestD = d
					centerHex = h
				}
			}

			// geometry：全部格子六边形顶点的凸包，与旧版多边形渲染管道兼容（§25.4）。
			const allCorners = cellsOfRegion.flatMap((h) => hexCorners(h.q, h.r, HEX_SIZE))
			const hull = convexHull(allCorners)
			const geometry = hull.length >= 3 ? hull : hexCorners(centerHex.q, centerHex.r, HEX_SIZE)

			regions.push({
				id: regionId,
				name: isCapital ? `${preset.name} 首都区` : `${preset.name} 领区 ${idx + 1}`,
				owner_country_id: preset.id,
				controller_country_id: preset.id,
				population: Math.round(
					(isCapital ? 900 : 500) + rng() * 400 * (cellsOfRegion.length / AVG_CELLS_PER_REGION),
				),
				food_output: Math.round((isCapital ? 90 : 120) + rng() * 60),
				industrial_output: Math.round((isCapital ? 160 : 80) + rng() * 60),
				terrain,
				fortification_level: isCapital ? 1 : 0,
				infrastructure: clamp01(0.4 + rng() * 0.5),
				neighbors: [] as string[],
				geometry,
				// §25.4：新增可选字段，与旧场景向后兼容。
				hex_center: [centerHex.q, centerHex.r],
				hex_cells: cellsOfRegion.map((h) => [h.q, h.r]),
				border_features: {} as Record<string, string[]>,
			})
		})

		// v1.27：侵略倾向逐国在用户设定区间内取值。旧写法
		// clamp01(aggressionBase * 0.7 + rng() * 0.4) 会溢出区间
		//（例如设定 0.30~0.70 实际会跑到 0.21~0.89），与开局面板的滑块承诺不符。
		const aggression = clamp01(randFloat(rng, p.aggressionMin, p.aggressionMax))
		const power = 0.45 + wNorm * 0.4
		countries.push({
			id: preset.id,
			name: preset.name,
			color: preset.color,
			treasury: Math.round(1600 + power * 2200),
			food_stock: Math.round(500 + power * 600),
			industry: clamp01(power),
			stability: clamp01(0.55 + rng() * 0.3),
			war_exhaustion: 0.0,
			diplomatic_reputation: clamp01(0.5 + rng() * 0.4),
			manpower_available: Math.round(1500 + power * 2200),
			military_quality: clamp01(0.45 + power * 0.45),
			logistics_capacity: Math.round((1.5 + power * 2.0) * 10) / 10,
			capital_region_id: capitalRegionId,
			// v1.37 修复：三项人格数值各自在**开局面板对应的区间条**内逐国随机取值，
			// 不再由侵略倾向的公式算出。旧实现：
			//   risk_tolerance = aggressionBase * 0.6 + rng() * 0.4
			//     （aggressionBase 是整个世界只抽一次的侵略基调，各国只叠噪声，
			//      且会溢出用户区间：设 0.30~0.70 实际跑到 0.18~0.82）
			//   honor_commitments = 0.9 - aggression * 0.5
			//     （完全由侵略倾向反推的定值，零随机成分，也无法单独设定）
			// diplomatic_style 仍来自国家预设（枚举风格，不是数值区间）。
			persona: {
				risk_tolerance: clamp01(randFloat(rng, p.riskToleranceMin, p.riskToleranceMax)),
				diplomatic_style: preset.style,
				aggression,
				honor_commitments: clamp01(randFloat(rng, p.honorCommitmentsMin, p.honorCommitmentsMax)),
			},
			// v1.14：全局统一的建议事项 / 不建议的事项，每国完整携带。
			advisories: [...ADVISORIES],
			discouraged_actions: [...DISCOURAGED_ACTIONS],
			readiness: clamp01(0.45 + rng() * 0.35),
			morale: clamp01(0.5 + rng() * 0.35),
		})
	}

	// §25.2/§25.5：根据六边形格相邻关系推导 Region 间邻接（自然产生非对称边界）与边界特征标签。
	const regionById = new Map(regions.map((r) => [r.id as string, r]))
	const neighborSets = new Map<string, Set<string>>()
	const borderFeatureSets = new Map<string, Map<string, Set<string>>>()
	for (const [hexKey, regionId] of regionOfHex.entries()) {
		for (const nKey of neighborKeys(hexKey)) {
			const nRegionId = regionOfHex.get(nKey)
			if (!nRegionId || nRegionId === regionId) continue
			if (!neighborSets.has(regionId)) neighborSets.set(regionId, new Set())
			neighborSets.get(regionId)!.add(nRegionId)

			const terrainA = regionById.get(regionId)!.terrain as string
			const terrainB = regionById.get(nRegionId)!.terrain as string
			const feats = borderFeaturesFor(terrainA, terrainB)
			if (feats.length > 0) {
				if (!borderFeatureSets.has(regionId)) borderFeatureSets.set(regionId, new Map())
				const m = borderFeatureSets.get(regionId)!
				if (!m.has(nRegionId)) m.set(nRegionId, new Set())
				feats.forEach((f) => m.get(nRegionId)!.add(f))
			}
		}
	}
	for (const region of regions) {
		const rid = region.id as string
		region.neighbors = [...(neighborSets.get(rid) ?? [])].sort()
		const bf: Record<string, string[]> = {}
		const m = borderFeatureSets.get(rid)
		if (m) {
			for (const [nid, feats] of m.entries()) bf[nid] = [...feats].sort()
		}
		region.border_features = bf
	}

	// §25.4 产物自检：写入快照/交给后端之前，每个 Region 必须落在 6~10 格。
	assertRegionCellBounds(
		regions.map((r) => (r.hex_cells as Array<[number, number]>).length),
		`buildHexScenario(seed=${p.seed})`,
	)

	return applyV2FeatureFlagsToGeneratedScenario({
		scenario_id: `frontend_hex_${p.seed}_${countryCount}x${regionsPerCountryTarget}`,
		random_seed: p.seed,
		name: p.name,
		description: `六边形生长生成（§25.2-25.4）：${countryCount} 国 / ${regions.length} 地区，种子 ${p.seed}。`,
		max_turns: p.maxTurns,
		countries,
		regions,
		treaties: [],
		// v1.25：六边形生成器是默认生成器，但一直漏写这个开关，后端默认 false，
		// 于是实际对局全部退回 Region 层作战（提示词给地区 ID、战斗不逐格易手）。
		hex_warfare: true,
		// v1.36：幕僚建言开关（世界级）。各国仍完整携带两份清单（Country 模型要求非空），
		// 是否写进提示词完全由这个开关决定。
		advisories_enabled: p.advisoriesEnabled === true,
		...ENGINE_CONSTANTS,
	}, {
		step1Enabled: p.v2Step1Enabled,
		step2Enabled: p.v2Step2Enabled,
	})
}
