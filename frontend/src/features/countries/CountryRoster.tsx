/**
 * CountryRoster：国家色块、国力趋势微型条、战争数、主动作图标、AgentCallStatus（§3.4 / §11.28）。
 * 点击选中并联动地图与时间线（通过 onSelect 回调由父组件实现）。
 */
import type { CountryProjection } from "../../types"
import { countryAbbreviation, textColorFor } from "../map/bandColors"
import { normalizedBandVisual, magnitudeBandVisual, actionIconFor } from "./bands"
import { AgentCallStatusBadge } from "../../components/AgentCallStatusBadge"

export type CountryRosterProps = {
	countries: CountryProjection[]
	selectedId?: string
	onSelect: (id: string) => void
}

function TrendBar({ label, band, kind }: { label: string; band: string; kind: "normalized" | "magnitude" }): JSX.Element {
	const visual = kind === "normalized" ? normalizedBandVisual(band) : magnitudeBandVisual(band)
	return (
		<div className="country-roster__trend-row">
			<span className="country-roster__trend-label">{label}</span>
			<div className="country-roster__trend-track" role="meter" aria-valuetext={visual.label}>
				<div
					className={`country-roster__trend-fill country-roster__trend-fill--${visual.colorToken}`}
					style={{ width: `${visual.widthPercent}%` }}
				/>
			</div>
			<span className="country-roster__trend-word">{visual.label}</span>
		</div>
	)
}

export function CountryRoster(props: CountryRosterProps): JSX.Element {
	const { countries, selectedId, onSelect } = props
	return (
		<div className="country-roster-wrap">
			<header className="panel-heading">
				<div><span className="panel-heading__eyebrow" aria-hidden="true">国家</span><h2>国家态势</h2></div>
				<span className="panel-heading__count">{countries.length} 国</span>
			</header>
		<ul className="country-roster" aria-label="国家列表">
			{countries.map((country) => {
				const isSelected = selectedId === country.id
				return (
					<li key={country.id}>
						<button
							type="button"
							className={`country-roster__item${isSelected ? " country-roster__item--selected" : ""}`}
							onClick={() => onSelect(country.id)}
							aria-pressed={isSelected}
						>
							<span
								className="country-roster__swatch"
								style={{ backgroundColor: country.color, color: textColorFor(country.color) }}
								aria-hidden="true"
							>
								{countryAbbreviation(country.name)}
							</span>
							<span className="country-roster__name">{country.name}</span>
							<span className={`country-roster__war-count${country.warCount > 0 ? " country-roster__war-count--active" : ""}`}>战争 {country.warCount}</span>
							<span className="country-roster__action-icon" aria-hidden="true">
								{actionIconFor(country.primaryActionIcon)}
							</span>
							{country.agentCallStatus && <AgentCallStatusBadge status={country.agentCallStatus} />}
							<div className="country-roster__trends">
								<TrendBar label="财政" band={country.treasuryBand} kind="magnitude" />
								<TrendBar label="稳定" band={country.stabilityBand} kind="normalized" />
								<TrendBar label="疲劳" band={country.exhaustionBand} kind="normalized" />
							</div>
						</button>
					</li>
				)
			})}
		</ul>
		</div>
	)
}
