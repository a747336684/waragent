/**
 * 三区域（地图 / 国家列表 / 时间线）共享选中状态。
 *
 * 选择状态纯由 selectedCountryId 驱动：
 * - CountryRoster 点击国家 -> 设置 selectedCountryId
 * - WorldMap 点击地区 -> 根据该地区 controllerCountryId 设置 selectedCountryId
 * - WorldMap 点击单个六边形格（v1.18）-> 同时记下 selectedCellKey、所属地区与实控国
 * - EventTimeline 筛选跃转同步 filters.countryId
 *
 * 本文件只导出纯函数 reducer，便于在无 React 环境下单独测试选中联动逻辑。
 */

export type SelectionState = {
	selectedCountryId?: string
	selectedRegionId?: string
	/** v1.18：选中的单个六边形格，键为 "q,r"。未选中格子时为 undefined。 */
	selectedCellKey?: string
}

export type SelectionAction =
	| { type: "SELECT_COUNTRY"; countryId: string }
	| { type: "SELECT_REGION"; regionId: string; controllerCountryId: string }
	| { type: "SELECT_CELL"; cellKey: string; regionId: string; controllerCountryId: string }
	| { type: "CLEAR" }

export function selectionReducer(state: SelectionState, action: SelectionAction): SelectionState {
	switch (action.type) {
		case "SELECT_COUNTRY":
			return { selectedCountryId: action.countryId, selectedRegionId: undefined, selectedCellKey: undefined }
		case "SELECT_REGION":
			// 选中整个地区时清掉格级选中，两者不同时高亮。
			return { selectedCountryId: action.controllerCountryId, selectedRegionId: action.regionId, selectedCellKey: undefined }
		case "SELECT_CELL":
			// 格级选中同时带出所属地区与实控国，保持三区联动不变。
			return {
				selectedCountryId: action.controllerCountryId,
				selectedRegionId: action.regionId,
				selectedCellKey: action.cellKey,
			}
		case "CLEAR":
			return {}
		default:
			return state
	}
}

export const initialSelectionState: SelectionState = {}
