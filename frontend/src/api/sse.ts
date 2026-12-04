/**
 * SSE 连接封装（§3.4 断线表现 + §11.28 事件载荷）。
 *
 * 断线时显示离线徽标并轮询 GET /state 恢复，不清空已有视图。本文件不处理 UI，
 * 只负责连接生命周期与回调分发。
 */

export type SsePhaseEvent = { simulation_id: string; turn: number; phase: string; phase_index: number }
export type SseTurnEvent = { simulation_id: string; turn: number; status: string }
export type SseAgentEvent = {
	simulation_id: string
	turn: number
	country_id: string
	status: string
	repair_used: boolean
	degraded: boolean
	// Commit 9（§14.2）：五席改造后同一国家一回合会有多条调用，旧存档不带这三个字段。
	seat?: string
	wave?: string
	court_session_id?: string
}

/** §14.2：一国一回合的朝议纪要已写入。载荷只给指针，不携带纪要正文。 */
export type SseCourtMinuteEvent = {
	simulation_id: string
	turn: number
	country_id: string
	minute_id: string
}
export type SseBattleEvent = {
	battle_id: string
	turn: number
	front_id: string
	target_region_id: string
	outcome: string
	control_changed: boolean
}
export type SseDomainEvent = {
	event_id: string
	turn: number
	domain: string
	type: string
	actor_country_ids: string[]
	description: string
}
export type SseFailureEvent = { simulation_id: string; turn: number; error_code: string; message: string }

export type SseHandlers = {
	onTurn?: (e: SseTurnEvent) => void
	onPhase?: (e: SsePhaseEvent) => void
	onAgent?: (e: SseAgentEvent) => void
	onBattle?: (e: SseBattleEvent) => void
	onEvent?: (e: SseDomainEvent) => void
	onFailure?: (e: SseFailureEvent) => void
	onCourtMinute?: (e: SseCourtMinuteEvent) => void
	onConnectionChange?: (connected: boolean) => void
}

const EVENT_NAME_MAP: Record<string, keyof SseHandlers> = {
	"turn.started": "onTurn",
	"turn.completed": "onTurn",
	// §14.2：新发布端只发 turn.phase_changed，旧名 phase.changed 保留一个兼容版本。
	"turn.phase_changed": "onPhase",
	"phase.changed": "onPhase",
	"agent.status_changed": "onAgent",
	"battle.resolved": "onBattle",
	"event.created": "onEvent",
	"simulation.failed": "onFailure",
	"court.minute_created": "onCourtMinute",
	"state.invalidated": "onEvent",
}

export type SseConnection = { close: () => void }

export function connectSimulationStream(
	simId: string,
	handlers: SseHandlers,
	viewpoint: "GOD_VIEW" | "COUNTRY_VIEW" = "GOD_VIEW",
	countryId?: string,
): SseConnection {
	const qs = new URLSearchParams({ viewpoint })
	if (countryId) qs.set("country_id", countryId)
	const source = new EventSource(`/api/simulations/${simId}/stream?${qs.toString()}`)

	for (const [eventName, handlerKey] of Object.entries(EVENT_NAME_MAP)) {
		source.addEventListener(eventName, (rawEvent: MessageEvent<string>) => {
			try {
				const payload = JSON.parse(rawEvent.data)
				const handler = handlers[handlerKey] as ((p: unknown) => void) | undefined
				handler?.(payload)
			} catch {
				// 忽略无法解析的帧，不中断连接
			}
		})
	}

	source.onopen = () => handlers.onConnectionChange?.(true)
	source.onerror = () => handlers.onConnectionChange?.(false)

	return {
		close: () => source.close(),
	}
}
