/**
 * 后端 HTTP 客户端（§3.3.1）。封装 fetch 调用，并将后端 snake_case 投影归一化为
 * 前端 camelCase 展示类型（见 normalize.ts）。本文件不做任何业务重算。
 */
import type {
	CountryDetail,
	AgentCallProjection,
	EventFilters,
	EventProjection,
	SimulationStatus,
	SimulationSummary,
	StateProjection,
	Viewpoint,
	WarDetail,
} from "../types"
import {
	normalizeCountryDetail,
	normalizeAgentCall,
	normalizeCourtMinutes,
	normalizeCourtStateResponse,
	normalizeEvents,
	normalizeSimulationSummary,
	normalizeState,
	normalizeWarDetail,
} from "./normalize"

const API_BASE = "/api"
export async function getAgentCalls(simId:string,turn:number,viewpoint:Viewpoint,countryId?:string):Promise<AgentCallProjection[]>{const qs=new URLSearchParams({turn:String(turn),viewpoint});if(countryId)qs.set("country_id",countryId);const raw=await request<Array<Record<string,unknown>>>(`/simulations/${simId}/agent-calls?${qs}`);return raw.map(normalizeAgentCall)}

export class ApiError extends Error {
	status: number
	code?: string
	constructor(status: number, message: string, code?: string) {
		super(message)
		this.status = status
		this.code = code
	}
}

async function request<T = Record<string, unknown>>(path: string, init?: RequestInit): Promise<T> {
	const res = await fetch(`${API_BASE}${path}`, {
		headers: { "Content-Type": "application/json" },
		...init,
	})
	if (!res.ok) {
		let code: string | undefined
		let message = `请求失败（${res.status}）`
		try {
			const body = (await res.json()) as { code?: string; message?: string }
			code = body.code
			if (body.message) message = body.message
		} catch {
			// 非 JSON 错误体，保留默认提示
		}
		throw new ApiError(res.status, message, code)
	}
	return (await res.json()) as T
}

export async function getSimulation(simId: string): Promise<SimulationSummary> {
	const raw = await request(`/simulations/${simId}`)
	return normalizeSimulationSummary(raw)
}

export async function startSimulation(simId: string): Promise<SimulationSummary> {
	const raw = await request(`/simulations/${simId}/start`, { method: "POST" })
	return normalizeSimulationSummary(raw)
}

export async function pauseSimulation(simId: string): Promise<SimulationSummary> {
	const raw = await request(`/simulations/${simId}/pause`, { method: "POST" })
	return normalizeSimulationSummary(raw)
}

/** 前端建世界：直接提交完整场景对象（无需服务端 YAML 文件）。 */
export async function createSimulationFromScenario(input: {
	scenario: Record<string, unknown>
	maxTurns?: number
	randomSeed?: number
	/** 空串显式关闭文明层；classical 启用第二版第二步。 */
	rulesetId?: string
}): Promise<SimulationSummary> {
	const raw = await request("/simulations", {
		method: "POST",
		body: JSON.stringify({
			scenario: input.scenario,
			max_turns: input.maxTurns,
			random_seed: input.randomSeed,
			ruleset_id: input.rulesetId,
		}),
	})
	return normalizeSimulationSummary(raw)
}

/** 前端建世界（YAML 文本形式，可在页面上直接编辑后提交）。 */
export async function createSimulationFromYaml(input: {
	scenarioYaml: string
	maxTurns?: number
	randomSeed?: number
}): Promise<SimulationSummary> {
	const raw = await request("/simulations", {
		method: "POST",
		body: JSON.stringify({
			scenario_yaml: input.scenarioYaml,
			max_turns: input.maxTurns,
			random_seed: input.randomSeed,
		}),
	})
	return normalizeSimulationSummary(raw)
}

/** 已存在的模拟列表（入口页“继续已有世界”）。 */
export async function listSimulations(): Promise<SimulationSummary[]> {
	const raw = await request<Array<Record<string, unknown>>>("/simulations")
	return raw.map(normalizeSimulationSummary)
}

/** 永久删除一个世界及其全部历史（不可恢复）。 */
export function deleteSimulation(simId: string): Promise<{ simulation_id: string; deleted: Record<string, number> }> {
	return request(`/simulations/${simId}`, { method: "DELETE" })
}

/** 内置场景模板列表。 */
export function listScenarios(): Promise<ScenarioTemplate[]> {
	return request<ScenarioTemplate[]>("/scenarios")
}

/** 模板原始 YAML（前端可编辑后重新提交）。 */
export async function getScenarioYaml(fileId: string): Promise<string> {
	const raw = await request<{ file_id: string; yaml: string }>(`/scenarios/${fileId}/yaml`)
	return raw.yaml
}

export type ScenarioTemplate = {
	scenario_id: string
	file_id: string
	name: string
	description: string
	country_count: number
	region_count: number
	max_turns?: number | null
	random_seed?: number | null
}

export type LlmSettings = {
	base_url: string
	model: string
	temperature: number
	max_tokens: number
	timeout_seconds: number
	transport_retries: number
	global_concurrency: number
	per_country_concurrency: number
	enabled: boolean
	/** §6.5：兼容接口是否支持 system 角色 / 采样参数（由「测试连接」自动探测回写）。 */
	supports_system_role: boolean
	supports_sampling_params: boolean
	/** §6.6 各国模型分配。 */
	model_pool: string[]
	model_assignment_mode: "fixed" | "random"
	country_models: Record<string, string>
	/** §15.1：上次 GET /models 探测到的候选模型（缓存，供下拉框直接渲染）。 */
	discovered_models: string[]
	models_probed_at: string | null
	api_key_set: boolean
	api_key_preview: string
}

/** §15.1 模型探测结果。兼容接口未实现 /models 时 ok=false，但不视为故障。 */
export type LlmModelsResult = {
	ok: boolean
	models: string[]
	count: number
	base_url: string
	probed_at?: string | null
	cached?: boolean
	error?: string | null
	error_type?: string
	hint?: string
}

export type LlmProbeResult = {
	ok: boolean
	base_url: string
	model: string
	latency_ms?: number
	sample?: string
	error?: string
	error_type?: string
	/** §6.5：探测出的兼容接口能力与实际传输形态。 */
	supports_system_role?: boolean
	supports_sampling_params?: boolean
	transport_profile?: string
	/** §15.1：连接测试顺带做的模型探测结果。 */
	models?: string[]
	models_ok?: boolean
	models_error?: string | null
	notes?: string[]
}

/** 读取当前生效的 LLM 接入配置（不含完整 API Key）。 */
export function getLlmSettings(): Promise<LlmSettings> {
	return request<LlmSettings>("/settings/llm")
}

/** 保存 LLM 接入配置；api_key 留空则保留原值。 */
export function saveLlmSettings(patch: Partial<{
	base_url: string
	api_key: string
	model: string
	temperature: number
	max_tokens: number
	timeout_seconds: number
	enabled: boolean
	model_pool: string[]
	model_assignment_mode: "fixed" | "random"
	country_models: Record<string, string>
}>): Promise<LlmSettings> {
	return request<LlmSettings>("/settings/llm", { method: "PUT", body: JSON.stringify(patch) })
}

/** 读取上次探测缓存的模型列表（不发外部请求）。 */
export function getCachedLlmModels(): Promise<LlmModelsResult> {
	return request<LlmModelsResult>("/settings/llm/models")
}

/** 真实探测 GET {base_url}/models，拉取该服务端可用的模型名列表（§15.1）。 */
export function probeLlmModels(): Promise<LlmModelsResult> {
	return request<LlmModelsResult>("/settings/llm/models", { method: "POST" })
}

export type ModelAssignmentPreview = {
	mode: string
	model_pool: string[]
	seed?: number | null
	assignment: Record<string, string>
	counts: Record<string, number>
}

/** 预览“各国模型分配”结果（§6.6）：不落盘、不发外部请求。 */
export function previewModelAssignment(countryIds: string[], seed?: number): Promise<ModelAssignmentPreview> {
	return request<ModelAssignmentPreview>("/settings/llm/preview-assignment", {
		method: "POST",
		body: JSON.stringify({ country_ids: countryIds, seed: seed ?? null }),
	})
}

/** 真实发一次探测请求，确认能否调用 LLM。 */
export function testLlmSettings(): Promise<LlmProbeResult> {
	return request<LlmProbeResult>("/settings/llm/test", { method: "POST" })
}

export type AdvanceTurnResult = {
	turn: number
	phase_results: Record<string, number>
	events_count: number
	/** 下面四项为 LLM 透明度字段：未真正调用 LLM 时不得静默。 */
	llm_enabled?: boolean
	llm_calls_ok?: number
	llm_calls_degraded?: number
	degraded_countries?: string[]
	llm_errors?: string[]
	llm?: { enabled: boolean; base_url: string; model: string }
}

export function advanceTurn(
	simId: string,
	expectedTurn: number,
	idempotencyKey: string,
): Promise<AdvanceTurnResult> {
	return request(`/simulations/${simId}/turns/advance`, {
		method: "POST",
		body: JSON.stringify({ expected_turn: expectedTurn, idempotency_key: idempotencyKey }),
	})
}

/** 返回值不含 battles（后端 /state 当前不直接给出战斗列表），由调用方结合 getEvents 推导。 */
export async function getState(
	simId: string,
	params: { turn?: number; viewpoint: Viewpoint; countryId?: string },
): Promise<StateProjection> {
	const qs = new URLSearchParams()
	if (params.turn !== undefined) qs.set("turn", String(params.turn))
	qs.set("viewpoint", params.viewpoint)
	if (params.countryId) qs.set("country_id", params.countryId)
	const raw = await request(`/simulations/${simId}/state?${qs.toString()}`)
	return normalizeState(raw, [])
}

export async function getEvents(
	simId: string,
	filters: EventFilters,
	viewpoint: Viewpoint = "GOD_VIEW",
	viewerCountryId?: string,
): Promise<EventProjection[]> {
	const qs = new URLSearchParams()
	qs.set("viewpoint", viewpoint)
	if (viewpoint === "COUNTRY_VIEW" && viewerCountryId) qs.set("country_id", viewerCountryId)
	if (filters.fromTurn !== undefined) qs.set("from_turn", String(filters.fromTurn))
	if (filters.toTurn !== undefined) qs.set("to_turn", String(filters.toTurn))
	if (filters.domain) qs.set("domain", filters.domain)
	if (filters.warId) qs.set("war_id", filters.warId)
	const raw = await request(`/simulations/${simId}/events?${qs.toString()}`)
	return normalizeEvents(raw)
}

/** 战争详情（WarDrawer 正文，含 battles 列表供 BattleBreakdown 消费）。 */
export async function getWar(
	simId: string,
	warId: string,
	viewpoint: Viewpoint,
	countryId?: string,
): Promise<WarDetail> {
	const qs = new URLSearchParams()
	qs.set("viewpoint", viewpoint)
	if (countryId) qs.set("country_id", countryId)
	const raw = await request<Record<string, unknown>>(`/simulations/${simId}/wars/${warId}?${qs.toString()}`)
	return normalizeWarDetail(raw)
}

/**
 * 国家详情（CountryDrawer 五标签）。
 * 硬约束（由调用方在 UI 层保证）：COUNTRY_VIEW 下只应对本国调用本接口，不得用于查看他国精确数值。
 */
export async function getCountryDetail(
	simId: string,
	countryId: string,
	viewpoint: Viewpoint,
	viewpointCountryId?: string,
): Promise<CountryDetail> {
	const qs = new URLSearchParams()
	qs.set("viewpoint", viewpoint)
	// Step 13：告知服务端“谁在看”，服务端据此自行裁剪他国精确数值（不再仅靠前端拦截）。
	if (viewpointCountryId) qs.set("viewpoint_country_id", viewpointCountryId)
	const raw = await request<Record<string, unknown>>(`/simulations/${simId}/countries/${countryId}?${qs.toString()}`)
	return normalizeCountryDetail(raw)
}

/**
 * 导出模型语料（事后分析不同模型的“性格”）。
 * 只包含模型输入（system + user）、模型输出原文、必要元信息（回合/国家/模型/token/延迟）
 * 与决策落实摘要；不包含任何程序错误日志。
 * jsonl 适合用脚本做模型对比。
 */
export async function exportAgentCalls(
	simId: string,
	format: "text" | "json" | "jsonl" = "text",
): Promise<string> {
	const res = await fetch(`${API_BASE}/simulations/${simId}/agent-calls/export?format=${format}`)
	if (!res.ok) {
		throw new ApiError(res.status, `导出失败（${res.status}）`)
	}
	return await res.text()
}

/**
 * 导出程序诊断日志（定位 bug）。
 * 包含回合失败的异常与完整 traceback、所有未成功调用的错误码/合法值/降级原因，
 * 以及出错调用的 AI 原文片段；不包含完整 prompt。
 */
export async function exportDiagnostics(
	simId: string,
	format: "text" | "json" = "text",
): Promise<string> {
	const res = await fetch(`${API_BASE}/simulations/${simId}/diagnostics/export?format=${format}`)
	if (!res.ok) {
		throw new ApiError(res.status, `导出失败（${res.status}）`)
	}
	return await res.text()
}

/** 最后一次回合失败的异常与堆栈（排查用）。 */
export async function getLastTurnError(simId: string): Promise<{
	simulation_id: string
	last_turn_error: { error_type: string; message: string; traceback: string } | null
}> {
	return await request(`/simulations/${simId}/diagnostics/last-error`)
}

/** 把文本内容以文件形式下载到本地。 */
export function downloadTextFile(filename: string, content: string): void {
	const blob = new Blob([content], { type: "text/plain;charset=utf-8" })
	const url = URL.createObjectURL(blob)
	const a = document.createElement("a")
	a.href = url
	a.download = filename
	document.body.appendChild(a)
	a.click()
	a.remove()
	URL.revokeObjectURL(url)
}

export function generateIdempotencyKey(): string {
	if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
		return crypto.randomUUID()
	}
	return `idem-${Date.now()}-${Math.random().toString(36).slice(2)}`
}

// ──────────────────────────── Commit 9（court-ui）朝议接口 ──
import type { CourtMinuteProjection, CourtStateResponse } from "../types"

/**
 * 拉取朝议纪要（§14.1 GET /api/simulations/{id}/court-minutes）。
 *
 * @param simId 模拟 ID。
 * @param opts turn 缺省时后端返回最新回合；countryId 缺省时返回该回合全部国家。
 * @returns 已归一化的纪要列表。
 * @throws ApiError 后端返回非 2xx 时抛出；调用方负责降级展示，不得静默吞掉。
 */
export async function getCourtMinutes(
	simId: string,
	opts: { turn?: number; countryId?: string } = {},
): Promise<CourtMinuteProjection[]> {
	const qs = new URLSearchParams()
	if (opts.turn !== undefined) qs.set("turn", String(opts.turn))
	if (opts.countryId) qs.set("country_id", opts.countryId)
	const suffix = qs.toString() ? `?${qs}` : ""
	const raw = await request<Array<Record<string, unknown>>>(
		`/simulations/${simId}/court-minutes${suffix}`,
	)
	return normalizeCourtMinutes(raw)
}

/**
 * 拉取五席当前状态（§14.1 GET /api/simulations/{id}/court-state）。
 *
 * @param simId 模拟 ID。
 * @param countryId 只看某国；缺省返回全部国家。
 * @returns 形状恒定的响应（D-85：带过滤时也只是列表变短，不变形）。
 * @throws ApiError 后端返回非 2xx 时抛出。
 */
export async function getCourtState(
	simId: string,
	countryId?: string,
): Promise<CourtStateResponse> {
	const qs = new URLSearchParams()
	if (countryId) qs.set("country_id", countryId)
	const suffix = qs.toString() ? `?${qs}` : ""
	const raw = await request<Record<string, unknown>>(`/simulations/${simId}/court-state${suffix}`)
	return normalizeCourtStateResponse(raw)
}

export type { SimulationStatus }

// v1.40：「结束程序」已移除。结束方式改为在启动脚本所在终端按 Ctrl+C；
// 重新运行 start.ps1 即可一键重启并加载新版本，因此前端不再需要关停接口。
