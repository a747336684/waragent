/**
 * 地图无障碍辅助函数（纯函数）：国家缩写、占领纹理、前线/争议标识、文字对比色。
 * 不仅靠颜色区分状态（§3.4 无障碍要求）。
 */

export function countryAbbreviation(name: string): string {
	const trimmed = name.trim()
	if (trimmed.length === 0) return "??"
	// CJK：取前两个字符；非 CJK：取首字母大写组合（最多两位）
	if (/[\u4e00-\u9fff]/.test(trimmed)) {
		return trimmed.slice(0, 2)
	}
	const words = trimmed.split(/\s+/).filter(Boolean)
	if (words.length >= 2) {
		return (words[0]![0]! + words[1]![0]!).toUpperCase()
	}
	return trimmed.slice(0, 2).toUpperCase()
}

export function occupationPatternId(countryId: string): string {
	return `occupation-pattern-${countryId}`
}

export const FRONT_HIGHLIGHT_COLOR = "#dc2626"
export const CONTESTED_DASH = "3,2"

/** WCAG 相对亮度，用于选择黑/白文字以保证对比度。 */
export function relativeLuminance(hexColor: string): number {
	const hex = hexColor.replace("#", "")
	const r = parseInt(hex.slice(0, 2), 16) / 255
	const g = parseInt(hex.slice(2, 4), 16) / 255
	const b = parseInt(hex.slice(4, 6), 16) / 255
	const channel = (c: number) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
	return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
}

export function textColorFor(backgroundHex: string): string {
	return relativeLuminance(backgroundHex) > 0.5 ? "#111827" : "#ffffff"
}
