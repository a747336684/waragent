/**
 * WorldMap：归属底色、占领纹理、国界与争议边界、前线高亮、战斗标记（§3.4 / §11.2）。
 *
 * props 均为只读投影，不重算任何规则数值。
 *
 * v1.15 视觉重构：
 * 1. 修复“点击六边形出现方框”——旧实现给 <g role="button" tabIndex={0}> 命中了全局
 *    `[role="button"]:focus-visible { outline: 3px solid }`，而 SVG 分组的 outline 按**包围盒**
 *    绘制，必然是一个矩形。现改为禁用原生 outline，改用贴合六边形外沿的描边表现选中/焦点。
 * 2. 描边分层：格子内部只留极淡的蜂巢网格，地区界、国界、前线、争议、选中各走一层
 *    只画外沿的 path（见 hexOutline.ts），不再把每个格子都描成重边。
 * 3. 地形色调叠加、字号与地区名标注，提升可读性。
 *
 * v1.18 格级交互：
 * 1. 每个六边形自身可悬停 / 可点击（点击时 stopPropagation，否则立刻被父级地区点击覆盖）。
 * 2. 地形色调改为“按格取”——地形已细化到单格，不应整片地区刷同一种色。
 * 3. 选中单格时：单格画金色贴合描边，**同时**把它所属地区的整圈边界高亮并加一层极淡的
 *    覆盖色，确保“选中一格”永远能看清这一格属于哪个地区、地区边界在哪里。
 */
import { useMemo, useRef, useState } from "react"
import type { BattleMarker, FrontMarker, HexCellProjection, RegionProjection, Viewpoint } from "../../types"
import { countryAbbreviation, occupationPatternId, FRONT_HIGHLIGHT_COLOR, CONTESTED_DASH, textColorFor } from "./bandColors"
import {
	geometryToPoints,
	geometryCentroid,
	computeViewBox,
	isFrontBorderRegion,
	battlesForRegion,
	regionRenderPoints,
	HEX_RENDER_SIZE,
} from "./regionGeometry"
import { hexCorners } from "./hexLayout"
import { boundaryPath, mergeCells, type Cell } from "./hexOutline"
import { regionControlLabel, terrainLabel, entityName } from "../../i18n/labels"

export type WorldMapProps = {
	regions: RegionProjection[]
	fronts: FrontMarker[]
	battles: BattleMarker[]
	countryColors: Record<string, { color: string; name: string }>
	selectedId?: string
	viewpoint: Viewpoint
	onSelect: (id: string) => void
	/** v1.33：点击地图空白背景（非地区/格子）时触发，用于取消当前选中。 */
	onClear?: () => void
	/** v1.18：格级只读投影（GET /state 的 hex_grid）。旧快照缺省时自动回落到地区级交互。 */
	hexCells?: HexCellProjection[]
	selectedCellKey?: string
	onSelectCell?: (cell: HexCellProjection) => void
}

/** 地形叠加色（仅视觉，不参与任何规则）。 */
/** v1.31 缩放区间：1 = 恰好装下整个世界；小于 1 则四周留白（看起来更小）。 */
const MIN_ZOOM = 0.5
const MAX_ZOOM = 3
const DEFAULT_ZOOM = 0.75

const TERRAIN_TINT: Record<string, { color: string; opacity: number }> = {
	PLAINS: { color: "#a3e635", opacity: 0.1 },
	FOREST: { color: "#15803d", opacity: 0.24 },
	HILLS: { color: "#b45309", opacity: 0.2 },
	MOUNTAINS: { color: "#57534e", opacity: 0.34 },
	URBAN: { color: "#e2e8f0", opacity: 0.2 },
	COASTAL: { color: "#0ea5e9", opacity: 0.22 },
}

export function WorldMap(props: WorldMapProps): JSX.Element {
	const { regions, fronts, battles, countryColors, selectedId, onSelect, onClear, hexCells, selectedCellKey, onSelectCell } = props
	const [hoveredId, setHoveredId] = useState<string | undefined>(undefined)
	const [hoveredCellKey, setHoveredCellKey] = useState<string | undefined>(undefined)
	const baseViewBox = useMemo(() => computeViewBox(regions), [regions])
	// v1.31 缩放：默认 DEFAULT_ZOOM < 1，开局先拉远看全局；拖动条向右才逐步放大。
	const [zoom, setZoom] = useState(DEFAULT_ZOOM)
	// v1.33：拖动地图背景平移。pan 以 viewBox 坐标系记录相对世界中心的偏移量。
	const [pan, setPan] = useState({ x: 0, y: 0 })
	const svgRef = useRef<SVGSVGElement | null>(null)
	const containerRef = useRef<HTMLDivElement | null>(null)
	// v1.35.2：悬停数据框改为跟随光标。记录指针相对地图容器的位置，
	// 渲染时再根据容器边界决定向左/向上翻转，避免框体超出地图。
	const [cursor, setCursor] = useState<{ x: number; y: number } | undefined>(undefined)
	const dragRef = useRef<{ startX: number; startY: number; startPanX: number; startPanY: number; moved: boolean } | null>(null)
	const justDraggedRef = useRef(false)
	const viewBox = useMemo(() => {
		const k = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom))
		const width = baseViewBox.width / k
		const height = baseViewBox.height / k
		// 平移范围留一点余量，但不允许把整个世界拖出视野之外。
		const panLimitX = baseViewBox.width * 0.9
		const panLimitY = baseViewBox.height * 0.9
		const clampedPanX = Math.min(panLimitX, Math.max(-panLimitX, pan.x))
		const clampedPanY = Math.min(panLimitY, Math.max(-panLimitY, pan.y))
		const cx = baseViewBox.minX + baseViewBox.width / 2 + clampedPanX
		const cy = baseViewBox.minY + baseViewBox.height / 2 + clampedPanY
		return { minX: cx - width / 2, minY: cy - height / 2, width, height }
	}, [baseViewBox, zoom, pan])

	// 拖动背景平移地图：按住鼠标拖动即可移动视野。用“是否发生过明显位移”
	// 区分“拖动”与“点击”，避免松手时把这次拖动误判成点击选中/取消选中。
	const handleCanvasMouseDown = (event: React.MouseEvent<SVGSVGElement>) => {
		if (event.button !== 0) return
		dragRef.current = { startX: event.clientX, startY: event.clientY, startPanX: pan.x, startPanY: pan.y, moved: false }
	}
	const handleCanvasMouseMove = (event: React.MouseEvent<SVGSVGElement>) => {
		// 先记录光标位置（相对地图容器），供悬停数据框定位使用。
		const host = containerRef.current
		if (host) {
			const hostRect = host.getBoundingClientRect()
			setCursor({ x: event.clientX - hostRect.left, y: event.clientY - hostRect.top })
		}
		const drag = dragRef.current
		if (!drag) return
		const svg = svgRef.current
		if (!svg) return
		const rect = svg.getBoundingClientRect()
		if (rect.width === 0 || rect.height === 0) return
		const dxScreen = event.clientX - drag.startX
		const dyScreen = event.clientY - drag.startY
		if (Math.abs(dxScreen) > 3 || Math.abs(dyScreen) > 3) drag.moved = true
		const scaleX = viewBox.width / rect.width
		const scaleY = viewBox.height / rect.height
		setPan({ x: drag.startPanX - dxScreen * scaleX, y: drag.startPanY - dyScreen * scaleY })
	}
	const endCanvasDrag = () => {
		if (dragRef.current?.moved) justDraggedRef.current = true
		dragRef.current = null
	}
	const handleCanvasMouseLeave = () => {
		endCanvasDrag()
		setCursor(undefined)
	}
	// 点击空白背景（既不是地区也不是格子）时取消当前选中；命中判定用
	// target === currentTarget，只有点在 <svg> 本身（没有任何图形覆盖的地方）才成立，
	// 不会误伤地区/格子自己的 onClick（那些元素才是 event.target）。
	// 若刚发生过拖动，则整次点击都作废，避免拖完松手触发选中或取消选中。
	const handleCanvasClickCapture = (event: React.MouseEvent<SVGSVGElement>) => {
		if (justDraggedRef.current) {
			justDraggedRef.current = false
			event.stopPropagation()
			event.preventDefault()
			return
		}
		if (event.target === event.currentTarget) onClear?.()
	}
	const hoveredRegion = regions.find((r) => r.id === hoveredId)

	// 格级索引：键与后端 hex_grid 的键名一致（"q,r"）。
	const cellByKey = useMemo(() => {
		const map = new Map<string, HexCellProjection>()
		for (const cell of hexCells ?? []) map.set(cell.key, cell)
		return map
	}, [hexCells])

	const hoveredCell = hoveredCellKey ? cellByKey.get(hoveredCellKey) : undefined
	const selectedCell = selectedCellKey ? cellByKey.get(selectedCellKey) : undefined
	// 选中单格时，同步高亮它所属的整个地区（用户必须能看清这一格的地区边界）。
	const highlightRegionId = selectedCell?.regionId ?? selectedId
	const hoveredCellRegion = hoveredCell ? regions.find((r) => r.id === hoveredCell.regionId) : undefined

	// v1.35.2：悬停数据框跟随光标。默认显示在光标右下方；当右侧/下方空间不够时
	// 自动翻到左侧/上方，保证框体始终完整可见。尺寸取 CSS 里的最大值估算，
	// 不需要测量真实 DOM，避免每次移动都触发重排。
	const TOOLTIP_W = 240
	const TOOLTIP_H = 132
	const TOOLTIP_GAP = 16
	const tooltipPos = (() => {
		if (!cursor) return undefined
		const host = containerRef.current
		const hostW = host?.clientWidth ?? 0
		const hostH = host?.clientHeight ?? 0
		const flipX = hostW > 0 && cursor.x + TOOLTIP_GAP + TOOLTIP_W > hostW
		const flipY = hostH > 0 && cursor.y + TOOLTIP_GAP + TOOLTIP_H > hostH
		const left = flipX ? Math.max(4, cursor.x - TOOLTIP_GAP - TOOLTIP_W) : cursor.x + TOOLTIP_GAP
		const top = flipY ? Math.max(4, cursor.y - TOOLTIP_GAP - TOOLTIP_H) : cursor.y + TOOLTIP_GAP
		return { left, top }
	})()
	// 光标位置未知（如键盘聚焦）时回退到原来的左下角固定位置。
	const tooltipStyle: React.CSSProperties = tooltipPos
		? { left: tooltipPos.left, top: tooltipPos.top, right: "auto", bottom: "auto" }
		: {}

	// 国界：同一“实际控制国”的全部格子合并后只画外沿，不再逐区重复描边。
	const countryOutlines = useMemo(() => {
		const byController = new Map<string, Array<Cell[] | undefined>>()
		for (const region of regions) {
			if (!region.hexCells || region.hexCells.length === 0) continue
			const list = byController.get(region.controllerCountryId) ?? []
			list.push(region.hexCells as Cell[])
			byController.set(region.controllerCountryId, list)
		}
		return [...byController.entries()].map(([countryId, groups]) => ({
			countryId,
			path: boundaryPath(mergeCells(groups), HEX_RENDER_SIZE),
		}))
	}, [regions])

	// 地区界 / 前线 / 争议 / 选中 四种描边共用同一条外沿 path。
	const regionOutlines = useMemo(() => {
		const map = new Map<string, string>()
		for (const region of regions) {
			if (!region.hexCells || region.hexCells.length === 0) continue
			map.set(region.id, boundaryPath(region.hexCells as Cell[], HEX_RENDER_SIZE))
		}
		return map
	}, [regions])

	const hasHexMap = regionOutlines.size > 0
	// v1.46：原 8.5 / 0.62 在 1080P 与 1440P 桌面上过小，尤其地区副标题
	// 会接近不可读。适度放大并保留地图坐标系内的自适应缩放。
	const labelSize = hasHexMap ? 10 : 3.7

	return (
		<div className="world-map" ref={containerRef}>
			<div className="world-map__legend" aria-label="地图图例">
				<span><i className="legend-line legend-line--front" />前线</span>
				<span><i className="legend-line legend-line--contested" />争议区</span>
				<span><i className="legend-pattern" />占领区</span>
				<span><i className="legend-line legend-line--selected" />已选地区</span>
				<span><i className="legend-line legend-line--cell" />已选格子</span>
			</div>
			<div className="world-map__zoom">
				<label htmlFor="world-map-zoom">缩放</label>
				<input
					id="world-map-zoom"
					type="range"
					min={MIN_ZOOM}
					max={MAX_ZOOM}
					step={0.05}
					value={zoom}
					aria-label="地图缩放"
					onChange={(event) => setZoom(Number(event.target.value))}
				/>
				<span>{Math.round(zoom * 100)}%</span>
				<button type="button" onClick={() => { setZoom(DEFAULT_ZOOM); setPan({ x: 0, y: 0 }) }}>复位</button>
			</div>
			<svg
				ref={svgRef}
				className="world-map__canvas"
				aria-label="世界地图"
				viewBox={`${viewBox.minX} ${viewBox.minY} ${viewBox.width} ${viewBox.height}`}
				preserveAspectRatio="xMidYMid meet"
				onMouseDown={handleCanvasMouseDown}
				onMouseMove={handleCanvasMouseMove}
				onMouseUp={endCanvasDrag}
				onMouseLeave={handleCanvasMouseLeave}
				onClickCapture={handleCanvasClickCapture}
			>
				<defs>
					{Object.keys(countryColors).map((countryId) => (
						<pattern
							key={countryId}
							id={occupationPatternId(countryId)}
							patternUnits="userSpaceOnUse"
							width={6}
							height={6}
							patternTransform="rotate(45)"
						>
							<rect width={6} height={6} fill={countryColors[countryId]!.color} />
							<line x1={0} y1={0} x2={0} y2={6} stroke="#000000" strokeOpacity={0.35} strokeWidth={2} />
						</pattern>
					))}
					<filter id="world-map-selection-glow" x="-30%" y="-30%" width="160%" height="160%">
						<feDropShadow dx="0" dy="0" stdDeviation={hasHexMap ? 2.4 : 0.8} floodColor="#8cc5ff" floodOpacity="0.85" />
					</filter>
					<filter id="world-map-land-shadow" x="-20%" y="-20%" width="140%" height="140%">
						<feDropShadow dx="0" dy={hasHexMap ? 2.5 : 0.6} stdDeviation={hasHexMap ? 3 : 0.8} floodColor="#04070d" floodOpacity="0.55" />
					</filter>
				</defs>

				{/* 第 1 层：可交互的地块填充 */}
				<g filter="url(#world-map-land-shadow)">
					{regions.map((region) => {
						const occupied = region.controlStatus === "OCCUPIED" && region.controllerCountryId !== region.ownerCountryId
						const fill = occupied
							? `url(#${occupationPatternId(region.controllerCountryId)})`
							: countryColors[region.ownerCountryId]?.color ?? "#cccccc"
						const tint = TERRAIN_TINT[String(region.terrain).toUpperCase()]
						const regionHexCells = region.hexCells
						const isSelected = selectedId === region.id
						const isHovered = hoveredId === region.id
						const classes = ["world-map__region"]
						if (isSelected) classes.push("world-map__region--selected")
						if (isHovered) classes.push("world-map__region--hovered")
						return (
							<g
								key={region.id}
								className={classes.join(" ")}
								tabIndex={0}
								role="button"
								aria-label={`${region.name}，所属 ${countryColors[region.ownerCountryId]?.name ?? entityName(region.ownerCountryId, undefined, "国家")}`}
								aria-pressed={isSelected}
								onFocus={() => setHoveredId(region.id)}
								onBlur={() => setHoveredId(undefined)}
								onMouseEnter={() => setHoveredId(region.id)}
								onMouseLeave={() => setHoveredId(undefined)}
								onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelect(region.id) } }}
								onClick={() => onSelect(region.id)}
							>
								{regionHexCells && regionHexCells.length > 0 ? (
									regionHexCells.map(([q, r]) => {
										const points = geometryToPoints(hexCorners(q, r, HEX_RENDER_SIZE))
										const cellKey = `${q},${r}`
										const cell = cellByKey.get(cellKey)
										// v1.18：地形已细化到单格，优先用该格自身地形着色，无格级数据时回落地区地形。
										const cellTint = (cell && TERRAIN_TINT[String(cell.terrain).toUpperCase()]) ?? tint
										// v1.35：占领状态必须按单格判定，不能因为回落到地区级而丢掉同一地区内部“部分格子被占领”的情况。
										const cellOwner = cell?.ownerCountryId ?? region.ownerCountryId
										const cellController = cell?.controllerCountryId ?? region.controllerCountryId
										const cellOccupied = cellController !== cellOwner
										const cellFill = cellOccupied
											? `url(#${occupationPatternId(cellController)})`
											: countryColors[cellOwner]?.color ?? "#cccccc"
										const cellSelected = selectedCellKey === cellKey
										const cellClasses = ["world-map__cell"]
										if (cell && onSelectCell) cellClasses.push("world-map__cell--interactive")
										if (cellSelected) cellClasses.push("world-map__cell--selected")
										if (hoveredCellKey === cellKey) cellClasses.push("world-map__cell--hovered")
										return (
											<g key={`${region.id}-${q}-${r}`}>
												<polygon
													className={cellClasses.join(" ")}
													points={points}
													fill={cellFill}
													role={cell && onSelectCell ? "button" : undefined}
													aria-label={cell && onSelectCell ? `格子 ${cellKey}，${region.name}` : undefined}
													aria-pressed={cell && onSelectCell ? cellSelected : undefined}
													aria-hidden={cell && onSelectCell ? undefined : "true"}
													onMouseEnter={cell ? () => setHoveredCellKey(cellKey) : undefined}
													onMouseLeave={cell ? () => setHoveredCellKey((prev) => (prev === cellKey ? undefined : prev)) : undefined}
													onClick={cell && onSelectCell ? (event) => { event.stopPropagation(); onSelectCell(cell) } : undefined}
												/>
												{cellTint && (
													<polygon
														points={points}
														fill={cellTint.color}
														fillOpacity={cellTint.opacity}
														pointerEvents="none"
														aria-hidden="true"
													/>
												)}
											</g>
										)
									})
								) : (
									<polygon
										className="world-map__cell"
										points={geometryToPoints(region.geometry)}
										fill={fill}
										stroke="#374151"
										strokeWidth={0.75}
										aria-hidden="true"
									/>
								)}
							</g>
						)
					})}
				</g>

				{/* 第 2 层：描边与标注（不参与命中，避免遮挡点击） */}
				<g pointerEvents="none">
					{/* 地区界：淡 */}
					{[...regionOutlines.entries()].map(([regionId, path]) => (
						<path key={`region-${regionId}`} d={path} fill="none" stroke="#0b1220" strokeOpacity={0.38} strokeWidth={1} strokeLinecap="round" />
					))}
					{/* 国界：浓 */}
					{countryOutlines.map(({ countryId, path }) => (
						<g key={`country-${countryId}`}>
							<path d={path} fill="none" stroke="#05080f" strokeOpacity={0.9} strokeWidth={3} strokeLinecap="round" strokeLinejoin="round" />
							<path d={path} fill="none" stroke="#e2e8f0" strokeOpacity={0.55} strokeWidth={1} strokeLinecap="round" strokeLinejoin="round" />
						</g>
					))}
					{/* 争议区：虚线描边 */}
					{regions
						.filter((region) => region.controlStatus === "CONTESTED" && regionOutlines.has(region.id))
						.map((region) => (
							<path
								key={`contested-${region.id}`}
								d={regionOutlines.get(region.id)!}
								fill="none"
								stroke="#e5e7eb"
								strokeWidth={1.8}
								strokeDasharray={CONTESTED_DASH}
							/>
						))}
					{/* 前线：红色描边 */}
					{regions
						.filter((region) => isFrontBorderRegion(region.id, fronts) && regionOutlines.has(region.id))
						.map((region) => (
							<path
								key={`front-${region.id}`}
								d={regionOutlines.get(region.id)!}
								fill="none"
								stroke={FRONT_HIGHLIGHT_COLOR}
								strokeWidth={2.4}
								strokeLinecap="round"
							/>
						))}
					{/* 选中地区：整圈外沿发光描边 + 极淡覆盖色（取代旧的矩形 outline）。
					    v1.18：选中单格时这里用的是该格所属地区，保证“格 + 地区边界”同时可见。 */}
					{highlightRegionId && regionOutlines.has(highlightRegionId) && (
						<g>
							<path
								d={regionOutlines.get(highlightRegionId)!}
								fill="#8cc5ff"
								fillOpacity={0.12}
								stroke="none"
							/>
							<path
								d={regionOutlines.get(highlightRegionId)!}
								fill="none"
								stroke="#8cc5ff"
								strokeWidth={2.8}
								strokeLinecap="round"
								strokeLinejoin="round"
								filter="url(#world-map-selection-glow)"
							/>
						</g>
					)}
					{/* v1.18 格级选中：只描这一格的六边形，不使用任何按包围盒绘制的 outline。 */}
					{selectedCell && (
						<>
							<polygon
								points={geometryToPoints(hexCorners(selectedCell.q, selectedCell.r, HEX_RENDER_SIZE))}
								fill="none"
								stroke="#05080f"
								strokeOpacity={0.85}
								strokeWidth={3.4}
								strokeLinejoin="round"
							/>
							<polygon
								points={geometryToPoints(hexCorners(selectedCell.q, selectedCell.r, HEX_RENDER_SIZE))}
								fill="none"
								stroke="#ffd479"
								strokeWidth={1.8}
								strokeLinejoin="round"
								filter="url(#world-map-selection-glow)"
							/>
						</>
					)}
					{/* 旧场景（无 hexCells）的选中仍描在多边形上 */}
					{selectedId && !regionOutlines.has(selectedId) &&
						regions
							.filter((region) => region.id === selectedId)
							.map((region) => (
								<polygon
									key={`legacy-selected-${region.id}`}
									points={geometryToPoints(region.geometry)}
									fill="none"
									stroke="#8cc5ff"
									strokeWidth={1.6}
									filter="url(#world-map-selection-glow)"
								/>
							))}
					{/* 标注：国家缩写 + 地区名 + 战斗标记 */}
					{regions.map((region) => {
						const [cx, cy] = geometryCentroid(regionRenderPoints(region))
						const battleCount = battlesForRegion(region.id, battles)
						const baseColor = countryColors[region.ownerCountryId]?.color ?? "#cccccc"
						const textColor = textColorFor(baseColor)
						return (
							<g key={`label-${region.id}`}>
								<text
									className="world-map__label"
									x={cx}
									y={cy}
									fontSize={labelSize}
									textAnchor="middle"
									fill={textColor}
								>
									{countryAbbreviation(countryColors[region.ownerCountryId]?.name ?? "??")}
								</text>
								{hasHexMap && (
									<text
										className="world-map__sublabel"
										x={cx}
										y={cy + labelSize}
										fontSize={labelSize * 0.72}
										textAnchor="middle"
										fill={textColor}
										fillOpacity={0.78}
									>
										{region.name}
									</text>
								)}
								{battleCount > 0 && (
									<text x={cx} y={cy - labelSize * 0.95} fontSize={labelSize * 1.15} textAnchor="middle" aria-hidden="true">
										⚔️
									</text>
								)}
							</g>
						)
					})}
				</g>
			</svg>
			{hoveredCell ? (
				/* v1.18：悬停在具体格子上时优先显示格级信息（地形已细化到单格）。 */
				<div className="world-map__tooltip world-map__tooltip--follow" role="tooltip" style={tooltipStyle}>
					<strong>
						{(hoveredCellRegion?.name ?? entityName(hoveredCell.regionId, undefined, "地区"))} · 格 ({hoveredCell.q},{hoveredCell.r})
					</strong>
					<div>地形：{terrainLabel(hoveredCell.terrain)}</div>
					<div>实控：{countryColors[hoveredCell.controllerCountryId]?.name ?? entityName(hoveredCell.controllerCountryId, undefined, "国家")}</div>
					<div>驻军：{hoveredCell.garrison !== undefined ? hoveredCell.garrison.toLocaleString() : hoveredCell.garrisonBand ?? "未知"}</div>
					<div>补给：{hoveredCell.supplied ? "畅通" : "被切断"}</div>
					{hoveredCell.isRegionCapital && <div>首府格</div>}
				</div>
			) : (
				hoveredRegion && (
					<div className="world-map__tooltip world-map__tooltip--follow" role="tooltip" style={tooltipStyle}>
						<strong>{hoveredRegion.name}</strong>
						<div>地形：{terrainLabel(hoveredRegion.terrain)}</div>
						<div>要塞等级：{hoveredRegion.fortificationLevel}</div>
						{hoveredRegion.outputBand && <div>产出：{hoveredRegion.outputBand}</div>}
						<div>控制状态：{regionControlLabel(hoveredRegion.controlStatus)}</div>
					</div>
				)
			)}
		</div>
	)
}
