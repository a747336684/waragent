/**
 * 地图几何辅助函数（纯函数）。
 *
 * §3.1.4 Region.geometry 为 `list[[x,y]]` SVG 多边形顶点（至少 3 个，由场景校验保证）。
 * 本文件不重算任何业务数值，只做纯展示层的几何转换。
 */

import type { RegionProjection } from "../../types"
import { hexCorners } from "./hexLayout"

/**
 * v1.1 六边形地图升级（§25.4/§25.6）：六边形渲染尺寸。
 * 必须与前端生成器 hexWorldGen.ts 的 HEX_SIZE 一致，否则同一份场景的凸包 geometry 与逐格多边形会错位。
 */
export const HEX_RENDER_SIZE = 18

/**
 * 地区的实际渲染顶点：带 hexCells 时用全部六边形角点，否则回退到旧版单张多边形 geometry。
 *
 * viewBox 与标注重心都必须走这个函数：后端为旧场景回填的 hex_cells 与旧 geometry 不在同一坐标系，
 * 若 viewBox 仍只按 geometry 计算，六边形会被画到可视区域之外，表现为“地图空白”。
 */
export function regionRenderPoints(region: RegionProjection): Array<[number, number]> {
	const cells = region.hexCells
	if (cells && cells.length > 0) {
		return cells.flatMap(([q, r]) => hexCorners(q, r, HEX_RENDER_SIZE))
	}
	return region.geometry
}

export function geometryToPoints(geometry: Array<[number, number]>): string {
	return geometry.map(([x, y]) => `${x},${y}`).join(" ")
}

export function geometryCentroid(geometry: Array<[number, number]>): [number, number] {
	if (geometry.length === 0) return [0, 0]
	const sum = geometry.reduce(
		(acc, [x, y]) => [acc[0] + x, acc[1] + y] as [number, number],
		[0, 0] as [number, number],
	)
	return [sum[0] / geometry.length, sum[1] / geometry.length]
}

export type ViewBox = { minX: number; minY: number; width: number; height: number }

/** 汇总全部地区顶点，计算能容纳全图的 viewBox，并留约 5% 边距。 */
export function computeViewBox(regions: RegionProjection[]): ViewBox {
	const allPoints = regions.flatMap((r) => regionRenderPoints(r))
	if (allPoints.length === 0) {
		return { minX: 0, minY: 0, width: 100, height: 100 }
	}
	const xs = allPoints.map((p) => p[0])
	const ys = allPoints.map((p) => p[1])
	const minX = Math.min(...xs)
	const maxX = Math.max(...xs)
	const minY = Math.min(...ys)
	const maxY = Math.max(...ys)
	const width = Math.max(1, maxX - minX)
	const height = Math.max(1, maxY - minY)
	const padX = width * 0.05
	const padY = height * 0.05
	return {
		minX: minX - padX,
		minY: minY - padY,
		width: width + padX * 2,
		height: height + padY * 2,
	}
}

/** 前线高亮：若地区 id 在任何 front 的 borderRegionsA/B 中，则高亮。 */
export function isFrontBorderRegion(
	regionId: string,
	fronts: Array<{ borderRegionsA: string[]; borderRegionsB: string[] }>,
): boolean {
	return fronts.some(
		(f) => f.borderRegionsA.includes(regionId) || f.borderRegionsB.includes(regionId),
	)
}

/** 战斗标记：本回合发生在该地区的战斗。 */
export function battlesForRegion(
	regionId: string,
	battles: Array<{ targetRegionId: string }>,
): number {
	return battles.filter((b) => b.targetRegionId === regionId).length
}
