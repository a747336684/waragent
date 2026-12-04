/**
 * 拉取与刷新 GET /state 与 /events 的 hook，SSE 断开时降级为轮询（§3.4 断线表现）。
 * 不清空已有视图：请求失败时保留上一次成功结果。
 *
 * 回放模式（步骤 11）：传入 replayTurn 后只拉取该历史回合的快照（GET /state?turn=N）一次，
 * 不建立 SSE 连接、不轮询（历史快照不会变化），且不拉取实时事件流外的新事件。
 */
import { useCallback, useEffect, useRef, useState } from "react"
import { getAgentCalls, getCourtMinutes, getCourtState, getEvents, getSimulation, getState } from "../api/client"
import { actionIconForRaw, clearTreasuryBaselineCache, primaryMilitaryAction } from "../api/normalize"
import { connectSimulationStream } from "../api/sse"
import { mergeMinutes, ministerCallsOf, monarchCallOf } from "../features/countries/courtView"
import type { AgentCallProjection, CourtMinuteProjection, CourtStateProjection, EventProjection, SimulationSummary, StateProjection, Viewpoint } from "../types"

const POLL_INTERVAL_MS = 4000

export function useSimulationState(
	simId: string,
	viewpoint: Viewpoint,
	countryId: string | undefined,
	replayTurn?: number,
) {
	const [state, setState] = useState<StateProjection | undefined>(undefined)
	const [events, setEvents] = useState<EventProjection[]>([])
	const [connected, setConnected] = useState(false)
	const [currentPhase, setCurrentPhase] = useState<string | undefined>(undefined)
	const [error, setError] = useState<string | undefined>(undefined)
	const [simulation, setSimulation] = useState<SimulationSummary | undefined>(undefined)
	const [agentCalls, setAgentCalls] = useState<AgentCallProjection[]>([])
	const [agentCallsUnavailable, setAgentCallsUnavailable] = useState(false)
	// Commit 9（§14.3）：四位大臣的调用与国家主状态分开存放。
	const [seatCallsByCountry, setSeatCallsByCountry] = useState<Record<string, AgentCallProjection[]>>({})
	const [courtMinutes, setCourtMinutes] = useState<CourtMinuteProjection[]>([])
	const [courtStates, setCourtStates] = useState<CourtStateProjection[]>([])
	const [courtUnavailable, setCourtUnavailable] = useState(false)
	const pollRef = useRef<ReturnType<typeof setInterval> | undefined>(undefined)
	const requestVersionRef = useRef(0)

	const refresh = useCallback(async () => {
		// App 会在 URL 尚未提供 sim 参数时先执行 hook。此时不得把空字符串
		// 插入路由路径，否则会请求 /api/simulations/state、/events 和 /stream。
		if (!simId) return
		const requestVersion = ++requestVersionRef.current
		try {
			const [nextState, nextEvents, nextSimulation] = await Promise.all([
				getState(simId, { viewpoint, countryId, turn: replayTurn }),
				getEvents(simId, replayTurn !== undefined ? { toTurn: replayTurn } : {}, viewpoint, countryId),
				getSimulation(simId),
			])
			let calls: AgentCallProjection[] = []
			try {
				calls = await getAgentCalls(simId, nextState.turn, viewpoint, viewpoint === "COUNTRY_VIEW" ? countryId : undefined)
				if (requestVersion === requestVersionRef.current) setAgentCallsUnavailable(false)
			} catch {
				// Agent 诊断信息是辅助投影；失败不得阻断地图、事件和回合状态。
				if (requestVersion === requestVersionRef.current) setAgentCallsUnavailable(true)
			}
			// 朝议投影同样是辅助信息：拿不到只降级「朝议」页签，不阻断地图与事件。
			let minutes: CourtMinuteProjection[] = []
			let seats: CourtStateProjection[] = []
			let courtFailed = false
			try {
				const scopedCountryId = viewpoint === "COUNTRY_VIEW" ? countryId : undefined
				const [nextMinutes, nextCourt] = await Promise.all([
					getCourtMinutes(simId, {
						turn: replayTurn !== undefined ? replayTurn : nextState.turn,
						countryId: scopedCountryId,
					}),
					getCourtState(simId, scopedCountryId),
				])
				minutes = nextMinutes
				seats = nextCourt.countries
			} catch {
				courtFailed = true
			}
			if (requestVersion !== requestVersionRef.current) return
			// §14.3 硬约束：国家主状态只认君主席位。若直接把五条调用按 countryId 入 Map，
			// 后一条大臣调用会覆盖前一条，地图就把某位大臣当成了国家决策（§17.3 阻断项）。
			const byCountry = new Map(
				nextState.countries.map((country) => [country.id, monarchCallOf(calls, country.id)]),
			)
			const seatCalls: Record<string, AgentCallProjection[]> = {}
			for (const country of nextState.countries) {
				seatCalls[country.id] = ministerCallsOf(calls, country.id)
			}
			setState({ ...nextState, status: nextSimulation.status, maxTurns: nextSimulation.maxTurns, countries: nextState.countries.map((country) => { const call = byCountry.get(country.id); return { ...country, agentCallStatus: call?.status, primaryActionIcon: actionIconForRaw(primaryMilitaryAction(call?.command?.military)) } }) })
			setEvents(nextEvents)
			setAgentCalls(calls)
			setSeatCallsByCountry(seatCalls)
			setCourtMinutes(minutes)
			setCourtStates(seats)
			setCourtUnavailable(courtFailed)
			setSimulation(nextSimulation)
			setError(undefined)
		} catch (err) {
			if (requestVersion !== requestVersionRef.current) return
			// 保留上一次成功视图，只记录错误供提示使用
			setError(err instanceof Error ? err.message : "未知错误")
		}
	}, [simId, viewpoint, countryId, replayTurn])

	/**
	 * 收到 court.minute_created 后只补拉纪要。
	 *
	 * 不清空地图、事件与花名册（§14.2）；回放模式直接跳过，
	 * 实时新纪要一律不得混入历史视图（§16.2-12）。
	 *
	 * @returns Promise；失败不抛出，只把 courtUnavailable 置位供 UI 提示。
	 */
	const refreshCourtMinutes = useCallback(async () => {
		if (!simId) return
		const replay = replayTurn !== undefined
		if (replay) return
		try {
			const incoming = await getCourtMinutes(simId, {
				countryId: viewpoint === "COUNTRY_VIEW" ? countryId : undefined,
			})
			setCourtMinutes((existing) => mergeMinutes(existing, incoming, { replay }))
			setCourtUnavailable(false)
		} catch {
			// 纪要是辅助投影，失败只降级「朝议」页签。
			setCourtUnavailable(true)
		}
	}, [simId, viewpoint, countryId, replayTurn])

	useEffect(() => {
		// 视角或回放范围改变时，不得短暂保留上一权限范围的投影。
		requestVersionRef.current += 1
		if (!simId) {
			setState(undefined)
			setEvents([])
			setAgentCalls([])
			setAgentCallsUnavailable(false)
			setSeatCallsByCountry({})
			setCourtMinutes([])
			setCourtStates([])
			setCourtUnavailable(false)
			setSimulation(undefined)
			setError(undefined)
			return
		}
		clearTreasuryBaselineCache(simId)
		setState(undefined)
		setEvents([])
		setAgentCalls([])
		setAgentCallsUnavailable(false)
		setSeatCallsByCountry({})
		setCourtMinutes([])
		setCourtStates([])
		setCourtUnavailable(false)
		setError(undefined)
		void refresh()
	}, [simId, viewpoint, countryId, replayTurn, refresh])

	useEffect(() => {
		// 没有模拟 ID 时不允许建立空路径 SSE 连接。
		if (!simId) {
			setConnected(false)
			return
		}
		// 回放模式下不连接实时流、不轮询：历史快照是静态的。
		if (replayTurn !== undefined) {
			setConnected(false)
			return
		}
		const connection = connectSimulationStream(simId, {
			onConnectionChange: (isConnected) => {
				setConnected(isConnected)
				if (isConnected && pollRef.current) {
					clearInterval(pollRef.current)
					pollRef.current = undefined
				}
				if (!isConnected && !pollRef.current) {
					pollRef.current = setInterval(() => void refresh(), POLL_INTERVAL_MS)
				}
			},
			onPhase: (e) => setCurrentPhase(e.phase),
			onTurn: () => void refresh(),
			onAgent: () => void refresh(),
			onBattle: () => void refresh(),
			onEvent: () => void refresh(),
			onFailure: () => void refresh(),
			// §14.2：纪要事件只补拉纪要，不整体刷新，避免地图闪烁。
			onCourtMinute: () => void refreshCourtMinutes(),
		}, viewpoint, countryId)
		return () => {
			connection.close()
			if (pollRef.current) clearInterval(pollRef.current)
			pollRef.current = undefined
		}
	}, [simId, refresh, refreshCourtMinutes, replayTurn, viewpoint, countryId])

	return { state, events, agentCalls, agentCallsUnavailable, seatCallsByCountry, courtMinutes, courtStates, courtUnavailable, connected, currentPhase, error, simulation, refresh, refreshCourtMinutes }
}
