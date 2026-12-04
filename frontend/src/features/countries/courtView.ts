/**
 * 朝议纪要的纯展示逻辑（Commit 9 / 施工文档 §12.1 固定五段、§14.3 CourtMinutesPanel 要求）。
 *
 * 本模块只做排序、分段、标签判定与历史/实时隔离：不含 JSX、不发请求、不做业务重算。
 * 抽成独立 .ts 是为了让 tests/unit/pureLogic.test.ts 能在无 DOM 的 node 环境直接运行
 * （与 features/countries/bands.ts 同一模式）。
 */
import { COURT_SEAT_ORDER } from "../../types"
import type { CourtMinuteProjection, CourtSeat, LimitSource, MemoSummaryProjection } from "../../types"

/** 五段的固定标识与顺序（§12.1）。数组顺序即渲染顺序，不随数据变化。 */
export const COURT_MINUTE_SECTION_IDS = ["memos", "lines", "ruling", "deviations", "readbacks"] as const

export type CourtMinuteSectionId = (typeof COURT_MINUTE_SECTION_IDS)[number]

export const COURT_MINUTE_SECTION_TITLE: Record<CourtMinuteSectionId, string> = {
	memos: "一、奏报摘要",
	lines: "二、两条线",
	ruling: "三、君主裁断",
	deviations: "四、越线与执行偏移",
	readbacks: "五、上回合回读",
}

/** 该段没有内容时的占位文案。段本身仍要渲染，不得整段消失。 */
export const COURT_MINUTE_SECTION_EMPTY_TEXT: Record<CourtMinuteSectionId, string> = {
	memos: "本回合没有任何奏报记录。",
	lines: "本回合没有可用的咨询线。",
	ruling: "本回合没有君主裁断记录。",
	deviations: "本回合没有越线，也没有执行偏移。",
	readbacks: "本回合没有回读与人事更替。",
}

const SEAT_RANK: Record<string, number> = {}
COURT_SEAT_ORDER.forEach((seat, index) => {
	SEAT_RANK[seat] = index
})

/**
 * 席位在固定顺序中的位次。
 *
 * @param seat 席位代码。
 * @returns 位次；未知席位（例如后端将来新增）返回末位，不抛错。
 */
export function seatRank(seat: CourtSeat | string): number {
	const rank = SEAT_RANK[seat]
	return rank === undefined ? COURT_SEAT_ORDER.length : rank
}

/**
 * 奏报摘要排序：急迫度降序 → 同急迫度按固定席位顺序 → 无急迫度（称病）排最后。
 *
 * 与后端 engine/court_minutes.py::_summary_sort_key 同口径。前端重排而不是信任传输顺序，
 * 是为了让历史纪要在后端排序规则变化之后仍然呈现同一顺序。
 *
 * @param summaries 任意顺序的奏报摘要。
 * @returns 排序后的新数组；入参不被修改。
 */
export function sortMemoSummaries(summaries: MemoSummaryProjection[]): MemoSummaryProjection[] {
	return [...summaries].sort((a, b) => {
		const aMissing = a.urgency === undefined ? 1 : 0
		const bMissing = b.urgency === undefined ? 1 : 0
		if (aMissing !== bMissing) return aMissing - bMissing
		const aRank = a.urgency === undefined ? 0 : -a.urgency
		const bRank = b.urgency === undefined ? 0 : -b.urgency
		if (aRank !== bRank) return aRank - bRank
		return seatRank(a.seat) - seatRank(b.seat)
	})
}

export type CourtMinuteSection = {
	id: CourtMinuteSectionId
	title: string
	/** 该段条目数，用于标题后的计数。 */
	itemCount: number
	/** 该段是否无内容；为 true 时渲染占位文案，而不是隐藏整段。 */
	empty: boolean
}

/**
 * 把一份纪要拆成固定五段。
 *
 * 硬约束（§12.1 / §14.3）：返回长度恒为 5、顺序恒定，空段也在列。
 *
 * @param minute 一份已归一化的纪要。
 * @returns 长度恒为 5 的段描述数组。
 */
export function buildCourtMinuteSections(minute: CourtMinuteProjection): CourtMinuteSection[] {
	const counts: Record<CourtMinuteSectionId, number> = {
		memos: minute.memoSummaries.length,
		lines: advisoryLineTextsOf(minute).length,
		ruling: Object.keys(minute.ruling.dispositions).length,
		deviations:
			minute.lineReport.projected.length + minute.lineReport.actual.length + minute.deviations.length
			+ (minute.reignGoalResultLine ? 1 : 0),
		readbacks: minute.readbacks.length + minute.replacements.length,
	}
	return COURT_MINUTE_SECTION_IDS.map((id) => ({
		id,
		title: COURT_MINUTE_SECTION_TITLE[id],
		itemCount: counts[id],
		empty: counts[id] === 0,
	}))
}

export type CourtBadgeTone = "danger" | "warn" | "info" | "neutral"

/**
 * 状态徽标。tone 只用于配色，label 永远自带文字：
 * §14.3 要求「颜色不是唯一状态表达」。
 */
export type CourtBadge = { key: string; label: string; tone: CourtBadgeTone }

/**
 * 单席徽标：称病、修复、降级、字段夹回。四者都不得省略（§12.1 第一段）。
 *
 * @param summary 一条奏报摘要。
 * @returns 徽标数组；正常完成且无夹回时为空数组。
 */
export function seatBadges(summary: MemoSummaryProjection): CourtBadge[] {
	const badges: CourtBadge[] = []
	if (summary.outcome === "SICK") badges.push({ key: "sick", label: "称病", tone: "danger" })
	if (summary.outcome === "REPAIRED") badges.push({ key: "repaired", label: "已修复", tone: "warn" })
	if (summary.outcome === "DEGRADED") badges.push({ key: "degraded", label: "已降级", tone: "warn" })
	if (summary.normalizationWarnings.length > 0) {
		badges.push({
			key: "clamped",
			label: `字段夹回 ${summary.normalizationWarnings.length}`,
			tone: "info",
		})
	}
	return badges
}

/**
 * 纪要级徽标：HOLD 兜底、裁断修复、理由截断、阳奉阴违、实际越线、人事更替、称病。
 *
 * @param minute 一份已归一化的纪要。
 * @returns 徽标数组；一切正常时为空数组。
 */
export function minuteBadges(minute: CourtMinuteProjection): CourtBadge[] {
	const badges: CourtBadge[] = []
	if (minute.ruling.holdDowngraded) badges.push({ key: "hold", label: "HOLD 兜底", tone: "danger" })
	if (minute.ruling.validationRepairUsed) badges.push({ key: "repair", label: "裁断已修复", tone: "warn" })
	if (minute.ruling.reasonTruncated) badges.push({ key: "truncated", label: "理由已截断", tone: "info" })
	const applied = minute.deviations.filter((d) => d.applied).length
	if (applied > 0) badges.push({ key: "deviation", label: `阳奉阴违 ${applied}`, tone: "danger" })
	const over = minute.lineReport.actual.filter((b) => b.status === "OVER").length
	if (over > 0) badges.push({ key: "over", label: `实际越线 ${over}`, tone: "warn" })
	if (minute.replacements.length > 0) {
		badges.push({ key: "replacement", label: `人事更替 ${minute.replacements.length}`, tone: "info" })
	}
	const sick = minute.memoSummaries.filter((s) => s.outcome === "SICK").length
	if (sick > 0) badges.push({ key: "sick", label: `称病 ${sick}`, tone: "warn" })
	return badges
}

/**
 * 额度值的展示形式。
 *
 * @param value 后端给的上限；缺失表示未知。
 * @returns 数字字符串，或「未知」——绝不写成 0（§8.2 / §12.1）。
 */
export function formatLimitValue(value: number | undefined): string {
	return value === undefined ? "未知" : String(value)
}

/**
 * 退化来源注记。
 *
 * @param source 阈值来源。
 * @returns MEMO 为正常来源返回空串；其余返回带括号的注记。
 */
export function limitSourceNote(source: LimitSource): string {
	if (source === "MEMO") return ""
	if (source === "DEGRADED_STOCK") return "（退化为真实存量）"
	return "（未知）"
}

/**
 * 第二段的人读行。
 *
 * 优先用后端附送的 advisory_line_texts；后端没给（旧版本纪要）时本地兜底，
 * 规则与后端 engine/court_minutes.py::advisory_line_texts 一致。
 *
 * @param minute 一份已归一化的纪要。
 * @returns 可直接展示的字符串数组。
 */
export function advisoryLineTextsOf(minute: CourtMinuteProjection): string[] {
	if (minute.advisoryLineTexts.length > 0) return minute.advisoryLineTexts
	const l = minute.advisoryLines
	return [
		`财政线：金 ${formatLimitValue(l.financeGold)}，人力 ${formatLimitValue(l.financeManpower)}，粮 ${formatLimitValue(l.financeFood)}${limitSourceNote(l.financeSource)}`,
		`内政线：可动员人力 ${formatLimitValue(l.interiorManpower)}${limitSourceNote(l.interiorSource)}`,
		`稳定代价：${formatLimitValue(l.stabilityCost)}${limitSourceNote(l.stabilityCostSource)}`,
	]
}

/**
 * 按国家/回合过滤纪要。
 *
 * @param minutes 纪要列表。
 * @param opts 过滤条件，两项都可缺省。
 * @returns 过滤后的新数组。
 */
export function filterMinutes(
	minutes: CourtMinuteProjection[],
	opts: { countryId?: string; turn?: number } = {},
): CourtMinuteProjection[] {
	return minutes.filter(
		(m) =>
			(opts.countryId === undefined || m.countryId === opts.countryId) &&
			(opts.turn === undefined || m.turn === opts.turn),
	)
}

/**
 * 已有纪要覆盖到的回合号，升序去重。供回合切换器使用。
 *
 * @param minutes 纪要列表。
 * @returns 升序去重后的回合号数组。
 */
export function availableMinuteTurns(minutes: CourtMinuteProjection[]): number[] {
	return [...new Set(minutes.map((m) => m.turn))].sort((a, b) => a - b)
}

/**
 * 选出要展示的纪要。
 *
 * @param minutes 纪要列表。
 * @param countryId 目标国家。
 * @param turn 目标回合；缺省时取该国最新回合。
 * @returns 命中的纪要；指定回合取不到时返回 undefined —— 不得回退到相邻回合冒充历史。
 */
export function pickMinute(
	minutes: CourtMinuteProjection[],
	countryId: string,
	turn?: number,
): CourtMinuteProjection | undefined {
	const mine = filterMinutes(minutes, { countryId })
	if (mine.length === 0) return undefined
	if (turn !== undefined) return mine.find((m) => m.turn === turn)
	return mine.reduce((best, m) => (m.turn > best.turn ? m : best), mine[0]!)
}

/**
 * 合并实时推送来的纪要。
 *
 * 硬约束（§14.3）：replay 模式下**不合并**，直接返回原列表 ——
 * 历史视图必须只看到该历史回合的数据，不得混入实时产生的新纪要。
 *
 * @param existing 当前已持有的纪要。
 * @param incoming 新拉取到的纪要。
 * @param opts replay 为 true 表示正在看历史回放。
 * @returns 合并（或原样返回）后的纪要列表，按回合升序、同回合按国家 ID 升序。
 */
export function mergeMinutes(
	existing: CourtMinuteProjection[],
	incoming: CourtMinuteProjection[],
	opts: { replay: boolean },
): CourtMinuteProjection[] {
	if (opts.replay) return existing
	const byId = new Map(existing.map((m) => [m.id, m]))
	for (const m of incoming) byId.set(m.id, m)
	return [...byId.values()].sort((a, b) => a.turn - b.turn || a.countryId.localeCompare(b.countryId))
}

/**
 * 信任方向的箭头符号。方向词（上升/下降/持平）由后端给，此处只补一个符号。
 *
 * @param direction 后端给的方向词。
 * @returns 箭头符号；未知方向返回水平箭头。
 */
export function trustDirectionSymbol(direction: string): string {
	if (direction === "上升") return "↑"
	if (direction === "下降") return "↓"
	return "→"
}

/**
 * 取某国的君主调用（§14.3 / §16.2-12：国家主状态只采用 MONARCH 那一条）。
 *
 * 旧单领袖记录没有 seat，视同国家主状态，保证旧存档界面不回归。
 *
 * @param calls 本回合全部调用记录。
 * @param countryId 目标国家。
 * @returns 君主调用；没有则返回旧单领袖记录；都没有返回 undefined。
 */
export function monarchCallOf<T extends { countryId: string; seat?: CourtSeat }>(
	calls: T[],
	countryId: string,
): T | undefined {
	const mine = calls.filter((c) => c.countryId === countryId)
	return mine.find((c) => c.seat === "MONARCH") ?? mine.find((c) => c.seat === undefined)
}

/**
 * 取某国四位大臣的调用，按固定席位顺序。
 *
 * @param calls 本回合全部调用记录。
 * @param countryId 目标国家。
 * @returns 大臣调用数组，不含君主与旧单领袖记录。
 */
export function ministerCallsOf<T extends { countryId: string; seat?: CourtSeat }>(
	calls: T[],
	countryId: string,
): T[] {
	return calls
		.filter((c) => c.countryId === countryId && c.seat !== undefined && c.seat !== "MONARCH")
		.sort((a, b) => seatRank(a.seat as CourtSeat) - seatRank(b.seat as CourtSeat))
}
