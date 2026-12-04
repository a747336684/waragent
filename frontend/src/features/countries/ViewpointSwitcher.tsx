/**
 * ViewpointSwitcher：GOD_VIEW/COUNTRY_VIEW 切换（§3.4：切换作用于地图/数据/事件/估计）。
 * 切换后由父组件重新以新视角拉取 GET /state、/events、/wars、/countries（本组件只负责选择 UI）。
 */
import type { Viewpoint } from "../../types"

export type ViewpointSwitcherProps = {
	viewpoint: Viewpoint
	countryOptions: Array<{ id: string; name: string }>
	selectedCountryId?: string
	onChange: (viewpoint: Viewpoint, countryId?: string) => void
}

export function ViewpointSwitcher(props: ViewpointSwitcherProps): JSX.Element {
	const { viewpoint, countryOptions, selectedCountryId, onChange } = props
	return (
		<div className="viewpoint-switcher" role="group" aria-label="观察视角">
			<label htmlFor="viewpoint-select">视角</label>
			<select
				id="viewpoint-select"
				value={viewpoint}
				onChange={(e) => {
					const next = e.target.value as Viewpoint
					const cid = next === "COUNTRY_VIEW" ? (selectedCountryId ?? countryOptions[0]?.id) : undefined; if (next === "COUNTRY_VIEW" && !cid) return; onChange(next, cid)
				}}
			>
				<option value="GOD_VIEW">上帝视角</option>
				<option value="COUNTRY_VIEW">国家视角</option>
			</select>
			{viewpoint === "COUNTRY_VIEW" && (
				<select
					value={selectedCountryId}
					aria-label="国家视角选择"
					onChange={(e) => onChange("COUNTRY_VIEW", e.target.value)}
				>
					{countryOptions.map((c) => (
						<option key={c.id} value={c.id}>
							{c.name}
						</option>
					))}
				</select>
			)}
		</div>
	)
}
