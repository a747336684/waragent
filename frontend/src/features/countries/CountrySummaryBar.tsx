/**
 * CountrySummaryBar（v1.40 UI）：选中国家后，概览数值平铺在主区顶部。
 *
 * 为什么新增：过去点一个国家会从右侧滑出抽屉，最常看的“概览”被埋在抽屉第一个标签里，
 * 既遮住地图，又要多点一次才能看数。现在概览常驻在地图上方一条卡片带里，
 * 抽屉只负责领导者 / 外交 / 军事 / 记忆这类深度信息。
 *
 * 硬约束（沿用抽屉的规则）：COUNTRY_VIEW 下查看他国不请求详情接口，只展示花名册档位词；
 * 数值一律由后端给出，本组件只做格式化与档位配色，不做任何推断或换算。
 */
import { useEffect, useState } from "react"
import type { CountryDetail, CountryProjection, Viewpoint } from "../../types"
import { getCountryDetail } from "../../api/client"
import { governmentStatusLabel } from "../../i18n/labels"
import { textColorFor } from "../map/bandColors"
import { magnitudeBandVisual, normalizedBandVisual } from "./bands"

export type CountrySummaryBarProps = {
	simId: string
	projection: CountryProjection
	viewpoint: Viewpoint
	viewpointCountryId?: string
	onOpenDetail: () => void
}

/** 大数字统一千分位；字符串（后端已裁剪为档位词等）原样展示。 */
function num(value: number | string | undefined): string {
	if (value === undefined || value === null) return "—"
	if (typeof value === "number") return Math.round(value).toLocaleString()
	return value
}

/** 0–1 归一化指标改用百分比展示，比 0.62 这种裸小数直观。 */
function pct(value: number | undefined): string {
	if (typeof value !== "number") return "—"
	return `${Math.round(value * 100)}%`
}

function StatCard(props: {
	label: string
	value: string
	band?: string
	kind?: "normalized" | "magnitude"
}): JSX.Element {
	const { label, value, band, kind } = props
	const visual = band ? (kind === "magnitude" ? magnitudeBandVisual(band) : normalizedBandVisual(band)) : undefined
	return (
		<div className="country-summary__card">
			<span className="country-summary__card-label">{label}</span>
			<strong className="country-summary__card-value">{value}</strong>
			{visual && (
				<div className="country-summary__card-meter" role="meter" aria-valuetext={visual.label} aria-label={`${label}档位`}>
					<div
						className={`country-summary__card-fill country-summary__card-fill--${visual.colorToken}`}
						style={{ width: `${visual.widthPercent}%` }}
					/>
				</div>
			)}
			{visual && <span className="country-summary__card-band">{visual.label}</span>}
		</div>
	)
}

export function CountrySummaryBar(props: CountrySummaryBarProps): JSX.Element {
	const { simId, projection, viewpoint, viewpointCountryId, onOpenDetail } = props
	const restricted = viewpoint === "COUNTRY_VIEW" && projection.id !== viewpointCountryId
	const [detail, setDetail] = useState<CountryDetail | undefined>(undefined)

	useEffect(() => {
		if (restricted) {
			setDetail(undefined)
			return
		}
		let cancelled = false
		setDetail(undefined)
		getCountryDetail(simId, projection.id, viewpoint, viewpointCountryId)
			.then((d) => {
				if (!cancelled) setDetail(d)
			})
			.catch(() => {
				// 概览取不到时静默回落到档位词展示，不打断主界面。
			})
		return () => {
			cancelled = true
		}
	}, [simId, projection.id, viewpoint, viewpointCountryId, restricted])

	return (
		<section className="country-summary" aria-label={`${projection.name}概览`}>
			<div className="country-summary__identity">
				<span
					className="country-summary__swatch"
					style={{ backgroundColor: projection.color, color: textColorFor(projection.color) }}
					aria-hidden="true"
				/>
				<div>
					<strong>{projection.name}</strong>
					<span className="country-summary__meta">
						{detail ? governmentStatusLabel(detail.governmentStatus) : restricted ? "他国：仅档位估计" : "概览加载中…"}
						{` · 参战 ${projection.warCount} 场`}
					</span>
				</div>
			</div>
			<div className="country-summary__cards">
				<div className="country-summary__group">
					<span className="country-summary__group-label">经济</span>
					<div className="country-summary__group-cards">
						<StatCard label="国库" value={num(detail?.treasuryExact)} band={projection.treasuryBand} kind="magnitude" />
						<StatCard label="回合收入" value={num(detail?.incomePerTurn)} />
						<StatCard label="粮食" value={num(detail?.foodStock)} />
					</div>
				</div>
				<div className="country-summary__group">
					<span className="country-summary__group-label">社会</span>
					<div className="country-summary__group-cards">
						<StatCard label="稳定" value={detail ? detail.stabilityBand : projection.stabilityBand} band={projection.stabilityBand} />
						<StatCard label="战争疲劳" value={detail ? detail.exhaustionBand : projection.exhaustionBand} band={projection.exhaustionBand} />
					</div>
				</div>
				<div className="country-summary__group">
					<span className="country-summary__group-label">军事</span>
					<div className="country-summary__group-cards">
						<StatCard label="已动员" value={num(detail?.manpowerMobilized)} />
						<StatCard label="预备兵源" value={num(detail?.manpowerAvailable)} />
						<StatCard label="素质" value={pct(detail?.militaryQuality)} />
						<StatCard label="士气" value={pct(detail?.morale)} />
						<StatCard label="战备" value={pct(detail?.readiness)} />
					</div>
				</div>
			</div>
			<div className="country-summary__actions">
				<span className="country-summary__pinned" title="切换地图或关闭详情后仍保留该国概览">
					<span aria-hidden="true" /> 固定概览
				</span>
				<button type="button" className="button button--compact" onClick={onOpenDetail}>
					打开国家档案
				</button>
			</div>
		</section>
	)
}
