/**
 * 国家列表微型趋势条纯函数（§11.25 档位词 -> 展示宽度/颜色，不重算任何真实数值）。
 *
 * 后端只给档位词（很低/偏低/中等/较高/很高，或充裕/尚可/吃紧/告急），本文件只将词
 * 映射为 UI 展示宽度百分比与颜色档，不进行任何推断或回归。
 */

const NORMALIZED_BAND_ORDER = ["很低", "偏低", "中等", "较高", "很高"] as const
const MAGNITUDE_BAND_ORDER = ["告急", "吃紧", "尚可", "充裕"] as const

export type BandVisual = { widthPercent: number; colorToken: "danger" | "warning" | "neutral" | "good"; label: string }

function bandVisualFromOrder(band: string, order: readonly string[]): BandVisual {
	const idx = order.indexOf(band as (typeof order)[number])
	if (idx === -1) {
		return { widthPercent: 50, colorToken: "neutral", label: band }
	}
	const widthPercent = Math.round(((idx + 1) / order.length) * 100)
	const colorToken: BandVisual["colorToken"] =
		idx === 0 ? "danger" : idx === order.length - 1 ? "good" : idx < order.length / 2 ? "warning" : "neutral"
	return { widthPercent, colorToken, label: band }
}

/** 归一化字段（industry/stability/exhaustion 等）档位词 -> 展示。 */
export function normalizedBandVisual(band: string): BandVisual {
	return bandVisualFromOrder(band, NORMALIZED_BAND_ORDER)
}

/** 量级字段（treasury/food_stock 等）档位词 -> 展示。 */
export function magnitudeBandVisual(band: string): BandVisual {
	return bandVisualFromOrder(band, MAGNITUDE_BAND_ORDER)
}

/** 主动作图标（仅作展示提示，不影响数据）。 */
export function actionIconFor(actionIcon: string | undefined): string {
	if (!actionIcon) return "•"
	return actionIcon
}
