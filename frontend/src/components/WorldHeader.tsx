/**
 * WorldHeader：世界名、回合 n/50、运行状态、视角切换（§3.4）。
 * 切换视角立即重取服务端投影（由父组件在 onViewpointChange 中实现）。
 * 视角选择 UI 抽取至 ViewpointSwitcher（步骤 11）。
 */
import type { SimulationStatus, Viewpoint } from "../types"
import { ViewpointSwitcher } from "../features/countries/ViewpointSwitcher"
import { SIMULATION_STATUS_LABEL } from "../i18n/labels"
import { Icon } from "./Icon"

const STATUS_LABEL = SIMULATION_STATUS_LABEL as Record<SimulationStatus, string>

export type WorldHeaderProps = {
	worldName: string
	turn: number
	maxTurns: number
	status: SimulationStatus
	viewpoint: Viewpoint
	countryOptions: Array<{ id: string; name: string }>
	selectedCountryId?: string
	onViewpointChange: (viewpoint: Viewpoint, countryId?: string) => void
	connected: boolean
}

export function WorldHeader(props: WorldHeaderProps): JSX.Element {
	const { worldName, turn, maxTurns, status, viewpoint, countryOptions, selectedCountryId, onViewpointChange, connected } = props
	return (
		<header className="world-header">
			<div className="world-header__brand">
				<span className="world-header__emblem"><Icon name="emblem" size={22} /></span>
				<div className="world-header__identity">
					<span className="world-header__kicker">WARAGENT · STRATEGIC COMMAND</span>
					<div className="world-header__title">
						<strong>{worldName}</strong>
						<span className="world-header__turn">第 {turn} / {maxTurns} 回合</span>
						<span className={`world-header__status world-header__status--${status.toLowerCase()}`}>
							{STATUS_LABEL[status]}
						</span>
					</div>
				</div>
			</div>
			<div className="world-header__controls">
				<span className={`world-header__signal${connected ? "" : " world-header__signal--offline"}`} aria-live="polite">
					<span className="world-header__signal-dot" aria-hidden="true" />
					{connected ? "实时同步" : "轮询恢复"}
				</span>
				<ViewpointSwitcher
					viewpoint={viewpoint}
					countryOptions={countryOptions}
					selectedCountryId={selectedCountryId}
					onChange={onViewpointChange}
				/>
			</div>
		</header>
	)
}
