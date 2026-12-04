/**
 * v1.28 / v1.29：世界外形掩膜生成器。
 *
 * v1.28 之前，世界轮廓由 `hexesInRadius({q:0,r:0}, radius)` 决定，永远是一个填满的正六边形。
 * v1.28 的第一版用「高斯团块 + 各向同性的径向惩罚 + 两轮多数决平滑」，结果仍然团团的：
 * 径向惩罚把轮廓拉回圆，平滑又把海岸磨平。v1.29 换成真正的地形学做法：
 *
 * 1. **域扭曲的分形噪声**（domain-warped fBm）：先用一层噪声把坐标本身扭歪，再采样主噪声。
 *    这是海岸线出现峡湾、岬角、内凹的根源，单层噪声只会得到圆滋滋的斑块。
 * 2. **各向异性 + 随机旋转**：大陆被随机拉长并旋转，不再与六边形网格的轴对齐。
 * 3. **傅里叶径向调制**：R(θ) = 1 + Σ a_k sin(kθ+φ_k)，把各向同性的边缘惩罚敲碎，
 *    彻底消除「看着还是个六边形/圆」的观感。
 * 4. **连通靠架桥而不靠平滑**：先允许噪声碎成多块，再用六边形直线把它们接成一体，
 *    副产品就是天然的狭窄地峡；最后再做一轮「海岸啻咬」把边缘弄碎。
 *
 * 三条硬约束（违反其一都会毁掉对局）：
 * 1. 陆地必须是**单一连通块**。前线、接壤、补给线全靠格邻接，被海隔开的国家永远无法交战，
 *    会直接退化成「安全躺赢攒钱」。
 * 2. 陆地格数必须 >= 各国面积预算之和，否则会出现「某国只抢到 5 格拼不出合法 Region」。
 * 3. 生成必须确定：同种子同参数必得同一张地图（只用传入的 rng）。
 */
import { hexToPixel, hexesInRadius, type Axial } from "../map/hexLayout"

export type WorldShape = "continent" | "lakes" | "peninsulas"

export const WORLD_SHAPES: ReadonlyArray<{ id: WorldShape; label: string; hint: string }> = [
	{ id: "continent", label: "单块不规则大陆", hint: "海岸碎、峡湾多，接壤面最完整" },
	{ id: "lakes", label: "大陆 + 内海湖泊", hint: "陆地仍全连通，内海切断部分进攻路线" },
	{ id: "peninsulas", label: "碎裂群岛状大陆", hint: "多瓣半岛 + 狭窄地峡，易形成咽喉战线" },
]

export const MIN_LAND_FILL_RATIO = 0.25
export const MAX_LAND_FILL_RATIO = 0.55
export const DEFAULT_LAND_FILL_RATIO = 0.4

export type WorldMask = {
	/** 陆地格的 "q,r" 键，已排序（保证确定性）。 */
	cells: string[]
	/** 最终使用的包围六边形半径。 */
	radius: number
	/** 实际达成的陆地占比。 */
	fillRatio: number
	/** 实际挖出的内海数量（仅 shape="lakes"）。 */
	lakes: number
	/** 海岸线粗糙度：边界边数 / 同面积正六边形的边界边数，1.0 = 规则六边形。 */
	ruggedness: number
}

/** 包围六边形最外层始终留海，否则陆地会被包围盒切平，又变回规则外形。 */
const SEA_RIM = 1

/** 不规则度验收线：低于它就重抽噪声重生一张，避免偶尔跑出一张团团的地图。 */
const MIN_RUGGEDNESS = 1.45

const DIRS: Array<[number, number]> = [
	[1, 0],
	[1, -1],
	[0, -1],
	[-1, 0],
	[-1, 1],
	[0, 1],
]

function key(q: number, r: number): string {
	return `${q},${r}`
}

function parse(k: string): Axial {
	const [q, r] = k.split(",").map(Number) as [number, number]
	return { q, r }
}

function neighborsOf(k: string): string[] {
	const { q, r } = parse(k)
	return DIRS.map(([dq, dr]) => key(q + dq, r + dr))
}

/** 轴向坐标下的六边形距离。 */
export function hexDistance(a: Axial, b: Axial): number {
	return (Math.abs(a.q - b.q) + Math.abs(a.q + a.r - b.q - b.r) + Math.abs(a.r - b.r)) / 2
}

/** 半径 R 的填满六边形的格数。 */
export function hexArea(radius: number): number {
	return 3 * radius * radius + 3 * radius + 1
}

/** 边界边数（陆地格朝向海洋/地图外的那些边）。 */
function perimeterOf(cells: Set<string>): number {
	let p = 0
	for (const k of cells) {
		for (const n of neighborsOf(k)) if (!cells.has(n)) p += 1
	}
	return p
}

/**
 * 海岸粗糙度：与「同面积的规则六边形」相比的周长倍数。
 * 规则六边形 = 1.0，数值越大轮廓越碎。
 */
export function ruggednessOf(cells: Set<string>): number {
	if (cells.size === 0) return 0
	const a = cells.size
	// 面积 a 的六边形半径（连续解）与其周长 6×(2R+1)
	const rEq = (-3 + Math.sqrt(9 - 12 * (1 - a))) / 6
	const baseline = Math.max(6, 6 * (2 * rEq + 1))
	return perimeterOf(cells) / baseline
}

function componentsOf(cells: Set<string>): Array<Set<string>> {
	const remaining = new Set(cells)
	const out: Array<Set<string>> = []
	while (remaining.size > 0) {
		const start = remaining.values().next().value as string
		const comp = new Set<string>([start])
		remaining.delete(start)
		const stack = [start]
		while (stack.length > 0) {
			const cur = stack.pop()!
			for (const n of neighborsOf(cur)) {
				if (remaining.has(n)) {
					remaining.delete(n)
					comp.add(n)
					stack.push(n)
				}
			}
		}
		out.push(comp)
	}
	return out.sort((a, b) => b.size - a.size)
}

function largestComponent(cells: Set<string>): Set<string> {
	const comps = componentsOf(cells)
	return comps[0] ?? new Set<string>()
}

function isConnected(cells: Set<string>): boolean {
	if (cells.size === 0) return false
	return largestComponent(cells).size === cells.size
}

/** 两格之间的六边形直线（立方坐标插值 + 舍入），用来把碎块接成地峡。 */
function hexLine(a: Axial, b: Axial): Axial[] {
	const n = hexDistance(a, b)
	if (n === 0) return [a]
	const ax = a.q
	const az = a.r
	const ay = -ax - az
	const bx = b.q
	const bz = b.r
	const by = -bx - bz
	const out: Axial[] = []
	for (let i = 0; i <= n; i += 1) {
		const t = i / n
		const x = ax + (bx - ax) * t
		const y = ay + (by - ay) * t
		const z = az + (bz - az) * t
		let rx = Math.round(x)
		let ry = Math.round(y)
		let rz = Math.round(z)
		const dx = Math.abs(rx - x)
		const dy = Math.abs(ry - y)
		const dz = Math.abs(rz - z)
		if (dx > dy && dx > dz) rx = -ry - rz
		else if (dy > dz) ry = -rx - rz
		else rz = -rx - ry
		out.push({ q: rx, r: rz })
	}
	return out
}

// ------------------------------------------------------------------ 噪声

/** 确定性哈希（0..1）。用 rng 抽一个盐，保证同种子同地图、异种子彻底不同。 */
function hash2(ix: number, iy: number, salt: number): number {
	const h = Math.sin(ix * 127.1 + iy * 311.7 + salt * 74.7) * 43758.5453123
	return h - Math.floor(h)
}

function smoothstep(t: number): number {
	return t * t * (3 - 2 * t)
}

/** 双线性插值的值噪声（0..1）。 */
function valueNoise(x: number, y: number, salt: number): number {
	const x0 = Math.floor(x)
	const y0 = Math.floor(y)
	const fx = smoothstep(x - x0)
	const fy = smoothstep(y - y0)
	const v00 = hash2(x0, y0, salt)
	const v10 = hash2(x0 + 1, y0, salt)
	const v01 = hash2(x0, y0 + 1, salt)
	const v11 = hash2(x0 + 1, y0 + 1, salt)
	const a = v00 + (v10 - v00) * fx
	const b = v01 + (v11 - v01) * fx
	return a + (b - a) * fy
}

/** 分形叠加噪声（0..1）。octaves 越多海岸细节越碎。 */
function fbm(x: number, y: number, salt: number, octaves: number, gain: number): number {
	let amp = 1
	let freq = 1
	let sum = 0
	let norm = 0
	for (let o = 0; o < octaves; o += 1) {
		sum += amp * valueNoise(x * freq, y * freq, salt + o * 17.3)
		norm += amp
		amp *= gain
		freq *= 2
	}
	return sum / norm
}

type ShapeProfile = {
	/** 主噪声基频（相对包围盒）：越高地块越碎。 */
	freq: number
	/** 分形层数。 */
	octaves: number
	/** 高频衰减：越大海岸细节越多。 */
	gain: number
	/** 域扭曲强度（相对包围盒）。 */
	warp: number
	/** 径向衰减强度：越小越可能顶到包围盒边缘。 */
	falloff: number
	/** 径向调制振幅：把圆形轮廓拉成星形/不规则多瓣。 */
	lobes: number
	/** 各向异性：大陆被拉长的程度。 */
	stretch: number
	/** 海岸啻咬概率：把边缘弄得参差不齐。 */
	nibble: number
	/** 允许架桥接回来的碎块最小格数（越小半岛越多）。 */
	bridgeMin: number
	/** 峭湾数：从海岸向内陆锚进去的窄长海水通道，不规则度的主要来源。 */
	fjords: number
	/** 单条峭湾的最大深度（格）。 */
	fjordDepth: number
}

const PROFILES: Record<WorldShape, ShapeProfile> = {
	continent: {
		freq: 2.6,
		octaves: 5,
		gain: 0.62,
		warp: 0.8,
		falloff: 0.75,
		lobes: 0.42,
		stretch: 0.4,
		nibble: 0.5,
		bridgeMin: 4,
		fjords: 7,
		fjordDepth: 5,
	},
	lakes: {
		freq: 2.4,
		octaves: 5,
		gain: 0.58,
		warp: 0.7,
		falloff: 0.8,
		lobes: 0.38,
		stretch: 0.35,
		nibble: 0.45,
		bridgeMin: 4,
		fjords: 6,
		fjordDepth: 4,
	},
	peninsulas: {
		freq: 3.6,
		octaves: 6,
		gain: 0.68,
		warp: 1.05,
		falloff: 0.62,
		lobes: 0.55,
		stretch: 0.6,
		nibble: 0.62,
		bridgeMin: 2,
		fjords: 11,
		fjordDepth: 7,
	},
}

/**
 * 生成陆地掩膜。
 *
 * 流程：域扭曲分形噪声 → 各向异性 + 傅里叶径向调制 → 取高位 N 格为陆 →
 * 架桥成单一连通块 → 海岸啻咬 → 不够面积就沿海岸长回来（保持碎感）。
 */
export function generateWorldMask(opts: {
	rng: () => number
	targetCells: number
	shape: WorldShape
	fillRatio: number
}): WorldMask {
	const { rng, targetCells, shape } = opts
	const fill = Math.min(MAX_LAND_FILL_RATIO, Math.max(MIN_LAND_FILL_RATIO, opts.fillRatio))
	const profile = PROFILES[shape] ?? PROFILES.continent

	let radius = 1
	while (hexArea(radius) * fill < targetCells) radius += 1

	let fallback: WorldMask | null = null
	// 每轮尝试都重抽噪声；半径每两轮才涨 1，避免包围盒大到把缩略图逗到需要折叠。
	for (let attempt = 0; attempt < 10; attempt += 1) {
		const r = radius + Math.floor(attempt / 2)
		const all = hexesInRadius({ q: 0, r: 0 }, r)
		const wanted = Math.max(targetCells, Math.round(all.length * fill))
		const rimPix = Math.max(1, r * Math.sqrt(3))

		// --- 每次尝试都抽一套全新的噪声盐与几何参数
		const salt = rng() * 1000
		const warpSalt = rng() * 1000
		const theta0 = rng() * Math.PI * 2
		const stretch = 1 + profile.stretch * (0.5 + rng())
		// 大陆中心故意偏离原点，不让轮廓围着地图中心对称
		const offAngle = rng() * Math.PI * 2
		const offDist = rimPix * 0.18 * rng()
		const ox = offDist * Math.cos(offAngle)
		const oy = offDist * Math.sin(offAngle)
		// 傅里叶径向调制：2~5 谐波，彻底打破各向同性
		const harmonics = [2, 3, 4, 5].map((k) => ({
			k,
			a: profile.lobes * (0.4 + rng()) * (1 / Math.sqrt(k)),
			p: rng() * Math.PI * 2,
		}))

		const scored: Array<{ k: string; v: number }> = []
		for (const h of all) {
			const [px0, py0] = hexToPixel(h.q, h.r, 1)
			const px = px0 - ox
			const py = py0 - oy
			// 旋转 + 拉长（让形状与网格轴脱钩）
			const rx = (px * Math.cos(theta0) - py * Math.sin(theta0)) / stretch
			const ry = (px * Math.sin(theta0) + py * Math.cos(theta0)) * stretch
			const nx = rx / rimPix
			const ny = ry / rimPix
			// 域扭曲：先把采样坐标本身揉歪
			const wx = nx + profile.warp * (fbm(nx * 1.7 + 5.2, ny * 1.7 + 1.3, warpSalt, 3, 0.5) - 0.5) * 2
			const wy = ny + profile.warp * (fbm(nx * 1.7 - 3.1, ny * 1.7 + 8.9, warpSalt + 31.7, 3, 0.5) - 0.5) * 2
			let v = fbm(wx * profile.freq + 100, wy * profile.freq + 100, salt, profile.octaves, profile.gain)
			// 傅里叶调制后的径向衰减
			const theta = Math.atan2(py, px)
			let mod = 1
			for (const hm of harmonics) mod += hm.a * Math.sin(hm.k * theta + hm.p)
			const dNorm = Math.hypot(px, py) / (rimPix * Math.max(0.35, mod))
			v -= profile.falloff * dNorm ** 2.4
			scored.push({ k: key(h.q, h.r), v })
		}
		scored.sort((a, b) => b.v - a.v || (a.k < b.k ? -1 : 1))

		const rimKeys = new Set<string>()
		for (const h of all) {
			if (Math.max(Math.abs(h.q), Math.abs(h.r), Math.abs(h.q + h.r)) > r - SEA_RIM) rimKeys.add(key(h.q, h.r))
		}
		const scoreOf = new Map(scored.map((s) => [s.k, s.v]))
		const usable = scored.filter((s) => !rimKeys.has(s.k))

		let land = new Set<string>(usable.slice(0, wanted).map((s) => s.k))

		// --- 只填单格孔（避免凭空出现一堆 1 格小湖），**不做平滑**，保住海岸碎感
		if (shape !== "lakes") {
			for (const s of usable) {
				if (land.has(s.k)) continue
				if (neighborsOf(s.k).every((n) => land.has(n))) land.add(s.k)
			}
		}

		// --- 架桥：把碎块用六边形直线接到主大陆，副产品是天然地峡
		let comps = componentsOf(land)
		const main = comps[0] ?? new Set<string>()
		for (const comp of comps.slice(1)) {
			if (comp.size < profile.bridgeMin) continue
			let from: Axial | null = null
			let to: Axial | null = null
			let bestD = Infinity
			for (const a of comp) {
				const pa = parse(a)
				for (const b of main) {
					const d = hexDistance(pa, parse(b))
					if (d < bestD) {
						bestD = d
						from = pa
						to = parse(b)
					}
				}
			}
			if (!from || !to || bestD > Math.max(3, Math.round(r * 0.6))) continue
			for (const cell of hexLine(from, to)) {
				const k = key(cell.q, cell.r)
				if (rimKeys.has(k)) continue
				land.add(k)
				main.add(k)
			}
			for (const c of comp) main.add(c)
		}
		land = largestComponent(land)

		// --- 海岸啻咬：临海面越大的格越容易被咬掉，但不得切断连通
		const coastal = [...land]
			.filter((k) => neighborsOf(k).filter((n) => !land.has(n)).length >= 3)
			.sort()
		for (const k of coastal) {
			if (land.size <= Math.max(targetCells, wanted * 0.82)) break
			const exposure = neighborsOf(k).filter((n) => !land.has(n)).length
			if (rng() > profile.nibble * (exposure / 6) * 1.8) continue
			const candidate = new Set(land)
			candidate.delete(k)
			if (!isConnected(candidate)) continue
			land = candidate
		}

		// --- 峭湾侵蚀：从海岸随机游走往内陆锚一条窄长水道。
		// 单纯靠噪声阈值得到的边界仍然是“大团块”，真正让地图看上去不规则的是这些向内切的口子。
		const fjordFloor = Math.max(targetCells, Math.round(wanted * 0.9))
		for (let f = 0; f < profile.fjords; f += 1) {
			if (land.size <= fjordFloor) break
			const coast = [...land].filter((k) => neighborsOf(k).some((n) => !land.has(n))).sort()
			if (coast.length === 0) break
			let cur = coast[Math.floor(rng() * coast.length)]!
			const depth = 2 + Math.floor(rng() * profile.fjordDepth)
			for (let step = 0; step < depth; step += 1) {
				if (land.size <= fjordFloor) break
				const candidate = new Set(land)
				candidate.delete(cur)
				if (!isConnected(candidate)) break
				land = candidate
				// 下一步朝“最深入内陆”的方向走，水道才会向里锚而不是沿岸削一圈
				const next = neighborsOf(cur)
					.filter((n) => land.has(n))
					.map((n) => ({ n, deep: neighborsOf(n).filter((m) => land.has(m)).length + rng() }))
					.sort((a, b) => b.deep - a.deep)
				if (next.length === 0) break
				cur = next[0]!.n
			}
		}

		// --- 面积不够：沿海岸按噪声得分长回来（仍然是噪声驱动，不会变回圆形）
		let guard = 0
		while (land.size < targetCells && guard < 20000) {
			guard += 1
			let best: string | null = null
			let bestV = -Infinity
			const seen = new Set<string>()
			for (const k of land) {
				for (const n of neighborsOf(k)) {
					if (land.has(n) || seen.has(n) || rimKeys.has(n)) continue
					seen.add(n)
					const v = scoreOf.get(n)
					if (v === undefined) continue
					if (v > bestV) {
						bestV = v
						best = n
					}
				}
			}
			if (!best) break
			land.add(best)
		}

		// --- 内海：只在深处挖，且不得切断陆地连通
		let lakes = 0
		if (shape === "lakes" && land.size > targetCells + 10) {
			const deep = [...land].filter((k) => neighborsOf(k).every((n) => land.has(n))).sort()
			const lakeTarget = 2 + Math.floor(rng() * 3)
			const used: Axial[] = []
			for (let i = 0; i < lakeTarget * 3 && deep.length > 0 && lakes < lakeTarget; i += 1) {
				const pick = parse(deep[Math.floor(rng() * deep.length)]!)
				if (used.some((u) => hexDistance(u, pick) < 4)) continue
				const lakeRadius = rng() < 0.5 ? 1 : 2
				const carved = new Set(
					hexesInRadius(pick, lakeRadius)
						.map((h) => key(h.q, h.r))
						.filter((k) => land.has(k)),
				)
				if (land.size - carved.size < targetCells) continue
				const candidate = new Set([...land].filter((k) => !carved.has(k)))
				if (!isConnected(candidate)) continue
				land = candidate
				used.push(pick)
				lakes += 1
			}
		}

		const mask: WorldMask = {
			cells: [...land].sort(),
			radius: r,
			fillRatio: Math.round((land.size / all.length) * 100) / 100,
			lakes,
			ruggedness: Math.round(ruggednessOf(land) * 100) / 100,
		}
		const ok = land.size >= targetCells && isConnected(land)
		if (ok && mask.ruggedness >= MIN_RUGGEDNESS) return mask
		if (ok && (!fallback || mask.ruggedness > fallback.ruggedness)) fallback = mask
	}

	if (fallback && fallback.cells.length >= targetCells) return fallback
	let safeRadius = 1
	while (hexArea(safeRadius) < targetCells) safeRadius += 1
	const full = new Set(hexesInRadius({ q: 0, r: 0 }, safeRadius).map((h) => key(h.q, h.r)))
	return {
		cells: [...full].sort(),
		radius: safeRadius,
		fillRatio: 1,
		lakes: 0,
		ruggedness: Math.round(ruggednessOf(full) * 100) / 100,
	}
}
