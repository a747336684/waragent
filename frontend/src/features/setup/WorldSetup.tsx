/**
 * 世界创建 / LLM 接入面板。
 *
 * 以前建世界必须在后端写 scenarios/*.yaml + curl POST，现在全部在这里完成：
 * 1. “生成世界”：前端直接生成场景（国家数/地区数/回合上限/种子/侵略倾向）。
 * 2. “内置模板”：拉取服务端模板 YAML，可在页面上编辑后提交。
 * 3. “继续已有世界”：选一个已有模拟直接进入。
 * 4. LLM 接入：base_url / api_key / model / 温度，带“测试连接”真实探测。
 * 5. 模型探测（§15.1）：“探测模型”拉取 GET {base_url}/models，把结果变成下拉候选。
 *    v1.19 起模型名不再手填（手填框已删除）：开局模型只能从探测结果里选，
 *    避免敲错一个兼容接口不存在的模型名导致整局回合全部失败。
 * 6. 各国模型分配（§6.6）：在候选里勾选多个模型组成 model_pool，开局时按种子确定性发牌；
 *    v1.19 新增“预览分配结果”，直接列出哪个国家用哪个模型，确认随机分配已打通。
 */
import { useCallback, useEffect, useMemo, useState } from "react"

import {
	ApiError,
	createSimulationFromScenario,
	createSimulationFromYaml,
	deleteSimulation,
	getCachedLlmModels,
	getLlmSettings,
	getScenarioYaml,
	listScenarios,
	listSimulations,
	probeLlmModels,
	previewModelAssignment,
	saveLlmSettings,
	testLlmSettings,
	type ModelAssignmentPreview,
	type LlmModelsResult,
	type LlmProbeResult,
	type LlmSettings,
	type ScenarioTemplate,
} from "../../api/client"
import type { SimulationSummary } from "../../types"
import { simulationStatusLabel, worldTitle } from "../../i18n/labels"
import {
	DEFAULT_BUILDER_PARAMS,
	previewSummary,
	type WorldBuilderParams,
} from "./scenarioBuilder"
import { MAX_LAND_FILL_RATIO, MIN_LAND_FILL_RATIO, WORLD_SHAPES, type WorldShape } from "./worldMask"
import { buildHexScenario } from "./hexWorldGen"
import {
	applyV2FeatureFlagsToGeneratedScenario,
	rulesetIdForV2FeatureFlags,
} from "./versionFeatures"
import { DualRangeSlider } from "./DualRangeSlider"
import hexSmallSnapshot from "./hexPresetSnapshots/hex_small.json"
import hexMediumSnapshot from "./hexPresetSnapshots/hex_medium.json"
import hexLargeSnapshot from "./hexPresetSnapshots/hex_large.json"
import hexAggressiveSnapshot from "./hexPresetSnapshots/hex_aggressive.json"
import hexBalanceSnapshot from "./hexPresetSnapshots/hex_balance.json"

// v1.1 六边形地形与国家生长系统（施工规格 §25.7）：预设开局布局。
// 旧版 default_world.yaml（8 国 24 区）作为其中一套预设，直接拼在本列表末尾（见 DEFAULT_WORLD_PRESET_ID）。
// 新算法的 5 套预设均使用固定种子离线固化为 JSON 快照（scripts/generateHexPresetSnapshots.ts 生成，
// 见 hexPresetSnapshots/*.json），在这里直接静态导入使用，避免每次开局重新计算导致地图不可复现（§25.7）。
// params 仅保留用于显示/参考，实际创建世界时优先使用固化快照（snapshot）。
const HEX_PRESETS: Array<{ id: string; label: string; params: WorldBuilderParams; snapshot: Record<string, unknown> }> = [
	{
		id: "hex_small",
		label: "六边形 · 小规模（4 国）",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形小规模", seed: 1101, countryCountMin: 4, countryCountMax: 4, regionsPerCountryMin: 3, regionsPerCountryMax: 3, maxTurns: 20, aggressionMin: 0.3, aggressionMax: 0.6 },
		snapshot: hexSmallSnapshot as Record<string, unknown>,
	},
	{
		id: "hex_medium",
		label: "六边形 · 中等规模（6 国）",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形中等规模", seed: 2202, countryCountMin: 6, countryCountMax: 6, regionsPerCountryMin: 3, regionsPerCountryMax: 5, maxTurns: 24, aggressionMin: 0.2, aggressionMax: 0.7 },
		snapshot: hexMediumSnapshot as Record<string, unknown>,
	},
	{
		id: "hex_large",
		label: "六边形 · 大规模（8 国）",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形大规模", seed: 3303, countryCountMin: 8, countryCountMax: 8, regionsPerCountryMin: 4, regionsPerCountryMax: 6, maxTurns: 30, aggressionMin: 0.2, aggressionMax: 0.8 },
		snapshot: hexLargeSnapshot as Record<string, unknown>,
	},
	{
		id: "hex_aggressive",
		label: "六边形 · 极端侵略（5 国）",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形极端侵略", seed: 4404, countryCountMin: 5, countryCountMax: 5, regionsPerCountryMin: 3, regionsPerCountryMax: 4, maxTurns: 24, aggressionMin: 0.7, aggressionMax: 1.0 },
		snapshot: hexAggressiveSnapshot as Record<string, unknown>,
	},
	{
		id: "hex_balance",
		label: "六边形 · 均势格局（6 国）",
		params: { ...DEFAULT_BUILDER_PARAMS, name: "六边形均势格局", seed: 5505, countryCountMin: 6, countryCountMax: 6, regionsPerCountryMin: 4, regionsPerCountryMax: 4, maxTurns: 24, aggressionMin: 0.35, aggressionMax: 0.45 },
		snapshot: hexBalanceSnapshot as Record<string, unknown>,
	},
]

type ServerYamlPreset = {
	id: string
	label: string
}

// 服务端 YAML 预设。file_id 固定为 scenarios/ 下的文件名去掉后缀
// （见 backend/app/api/scenarios.py）；这里将需要一键创建的对照组放进“预设布局”，
// 而不仅仅留在下方需要手动编辑的模板列表中。
export const SERVER_YAML_PRESETS: readonly ServerYamlPreset[] = [
	{
		id: "numeric_stress_world",
		label: "数值压力测试 · 4 国 30 回合（完整第二版／预置战争、商路与封锁条件）",
	},
	{
		id: "default_world",
		label: "经典默认布局 · default_world（8 国 24 区，已拟合六边形坐标）",
	},
	{
		id: "persona_ab_asteria_finance_stability",
		label: "人格 A/B 对照 A · Asteria 财政稳健（同世界 / 同种子）",
	},
	{
		id: "persona_ab_asteria_finance_trade",
		label: "人格 A/B 对照 B · Asteria 通商为本（仅换同一财政大臣人格）",
	},
]

type Props = {
	/** 创建成功或选定已有世界后的回调（由 App 写入 URL 与状态）。 */
	onEnterSimulation: (simId: string) => void
	/** 当前已进入的模拟（作为弹层使用时可关闭）。 */
	onClose?: () => void
}

function errText(err: unknown): string {
	if (err instanceof ApiError) return `${err.status}: ${err.message}`
	if (err instanceof Error) return err.message
	return String(err)
}

export function WorldSetup({ onEnterSimulation, onClose }: Props) {
	// v1.42：每次进入世界创建页都抽一个新的随机种子（刷新页面也会重新抽），
	// 避免每次启动都是同一个固定种子生成同一个世界；仍可手动输入或点“换一个种子”。
	const [params, setParams] = useState<WorldBuilderParams>(() => ({
		...DEFAULT_BUILDER_PARAMS,
		seed: Math.floor(Math.random() * 99999999) + 1,
	}))
	const [busy, setBusy] = useState(false)
	const [error, setError] = useState<string | null>(null)
	const [notice, setNotice] = useState<string | null>(null)

	const [sims, setSims] = useState<SimulationSummary[]>([])
	const [templates, setTemplates] = useState<ScenarioTemplate[]>([])
	const [yamlText, setYamlText] = useState("")
	const [yamlOpen, setYamlOpen] = useState(false)

	const [llm, setLlm] = useState<LlmSettings | null>(null)
	const [llmForm, setLlmForm] = useState({ base_url: "", api_key: "", model: "", temperature: 0.7 })
	const [probe, setProbe] = useState<LlmProbeResult | null>(null)
	const [probing, setProbing] = useState(false)

	// §15.1 模型探测：models 为可选候选项，空列表时退化为纯手填。
	const [models, setModels] = useState<string[]>([])
	const [modelsInfo, setModelsInfo] = useState<LlmModelsResult | null>(null)
	const [modelsBusy, setModelsBusy] = useState(false)
	// §6.6 各国模型分配。
	const [modelPool, setModelPool] = useState<string[]>([])
	const [assignMode, setAssignMode] = useState<"fixed" | "random">("fixed")
	// v1.19：开局前预览“哪个国家用哪个模型”，确认随机发牌真的生效。
	const [assignPreview, setAssignPreview] = useState<ModelAssignmentPreview | null>(null)
	const [assignBusy, setAssignBusy] = useState(false)

	const preview = useMemo(() => previewSummary(params), [params])
	const [presetBusyId, setPresetBusyId] = useState<string | null>(null)

	useEffect(() => {
		let alive = true
		void (async () => {
			try {
				const [simList, tpl, cfg] = await Promise.all([
					listSimulations().catch(() => [] as SimulationSummary[]),
					listScenarios().catch(() => [] as ScenarioTemplate[]),
					getLlmSettings(),
				])
				if (!alive) return
				setSims(simList)
				setTemplates(tpl)
				setLlm(cfg)
				setLlmForm({
					base_url: cfg.base_url,
					api_key: "",
					model: cfg.model,
					temperature: cfg.temperature,
				})
				// 先用后端缓存的探测结果填下拉框，不在进页时自动打兼容接口。
				setModels(cfg.discovered_models ?? [])
				setModelPool(cfg.model_pool ?? [])
				setAssignMode(cfg.model_assignment_mode === "random" ? "random" : "fixed")
			} catch (err) {
				if (alive) setError(errText(err))
			}
		})()
		return () => {
			alive = false
		}
	}, [])

	const handleCreateGenerated = useCallback(async () => {
		setBusy(true)
		setError(null)
		try {
			// §25.2-25.6：六边形生长算法是唯一生成器，不再提供旧版网格开关。
			const scenario = buildHexScenario(params)
			const sim = await createSimulationFromScenario({
				scenario,
				rulesetId: rulesetIdForV2FeatureFlags({
					step1Enabled: params.v2Step1Enabled,
					step2Enabled: params.v2Step2Enabled,
				}),
			})
			onEnterSimulation(sim.id)
		} catch (err) {
			setError(errText(err))
		} finally {
			setBusy(false)
		}
	}, [params, onEnterSimulation])

	// v1.1 §25.7：预设开局布局。优先使用固化快照（snapshot）直接创建世界，保证同一预设每次都是同一份地图（不重新运行生成算法）。
	const handleCreatePreset = useCallback(
		async (preset: (typeof HEX_PRESETS)[number]) => {
			setPresetBusyId(preset.id)
			setError(null)
			try {
				// 固定六边形预设与自定义世界共用同一组两级开关，避免预设绕过第二步。
				const flags = {
					step1Enabled: params.v2Step1Enabled,
					step2Enabled: params.v2Step2Enabled,
				}
				const scenario = applyV2FeatureFlagsToGeneratedScenario({
					...preset.snapshot,
					advisories_enabled: params.advisoriesEnabled,
				}, flags)
				const sim = await createSimulationFromScenario({
					scenario,
					rulesetId: rulesetIdForV2FeatureFlags(flags),
				})
				onEnterSimulation(sim.id)
			} catch (err) {
				setError(errText(err))
			} finally {
				setPresetBusyId(null)
			}
		},
		[onEnterSimulation, params.advisoriesEnabled, params.v2Step1Enabled, params.v2Step2Enabled],
	)

	// 服务端 YAML 预设直接创建，不经过“内置模板”的手动编辑流程。
	const handleCreateServerYamlPreset = useCallback(async (preset: ServerYamlPreset) => {
		setPresetBusyId(preset.id)
		setError(null)
		try {
			const scenarioYaml = await getScenarioYaml(preset.id)
			const sim = await createSimulationFromYaml({ scenarioYaml })
			onEnterSimulation(sim.id)
		} catch (err) {
			setError(errText(err))
		} finally {
			setPresetBusyId(null)
		}
	}, [onEnterSimulation])

	const handleLoadTemplate = useCallback(async (fileId: string) => {
		setBusy(true)
		setError(null)
		try {
			setYamlText(await getScenarioYaml(fileId))
			setYamlOpen(true)
		} catch (err) {
			setError(errText(err))
		} finally {
			setBusy(false)
		}
	}, [])

	// 删除世界：二次确认 + 删除后刷新列表。后端会连带清除该世界的回合/事件/快照。
	const [deletingId, setDeletingId] = useState<string | null>(null)
	const [deleteNotice, setDeleteNotice] = useState<string | null>(null)

	const handleDeleteSimulation = useCallback(
		async (sim: SimulationSummary) => {
			const title = worldTitle(sim.scenarioId)
			const confirmed = window.confirm(
				`确认删除${title}（已进行 ${sim.turn} 回合）？
该世界的全部回合、事件、战斗与 AI 决策记录将被永久删除，无法恢复。`,
			)
			if (!confirmed) return
			setDeletingId(sim.id)
			setDeleteNotice(null)
			try {
				await deleteSimulation(sim.id)
				const next = await listSimulations()
				setSims(next)
				setDeleteNotice(`已删除${title}。`)
			} catch (err) {
				setDeleteNotice(err instanceof ApiError ? `删除失败：${err.message}` : "删除失败，请稍后重试。")
			} finally {
				setDeletingId(null)
			}
		},
		[],
	)

	const handleCreateFromYaml = useCallback(async () => {
		setBusy(true)
		setError(null)
		try {
			const sim = await createSimulationFromYaml({ scenarioYaml: yamlText })
			onEnterSimulation(sim.id)
		} catch (err) {
			setError(errText(err))
		} finally {
			setBusy(false)
		}
	}, [yamlText, onEnterSimulation])

	const handleSaveLlm = useCallback(async () => {
		setBusy(true)
		setError(null)
		setNotice(null)
		try {
			const next = await saveLlmSettings({
				base_url: llmForm.base_url.trim(),
				api_key: llmForm.api_key.trim() || undefined,
				// v1.19：模型只能从探测结果里选；未选时不提交该字段，保留后端现有值。
				model: llmForm.model.trim() || undefined,
				temperature: llmForm.temperature,
				enabled: true,
				model_pool: modelPool,
				model_assignment_mode: assignMode,
			})
			setLlm(next)
			setLlmForm((f) => ({ ...f, api_key: "" }))
			setNotice("LLM 设置已保存，下一回合立即生效")
		} catch (err) {
			setError(errText(err))
		} finally {
			setBusy(false)
		}
	}, [llmForm, modelPool, assignMode])

	/**
	 * §15.1 模型探测。先把当前输入框里的 base_url / api_key 落盘再探，
	 * 否则用户改了地址但没点保存时，探到的会是旧接口的模型列表。
	 */
	const handleProbeModels = useCallback(async () => {
		setModelsBusy(true)
		setModelsInfo(null)
		try {
			const saved = await saveLlmSettings({
				base_url: llmForm.base_url.trim(),
				api_key: llmForm.api_key.trim() || undefined,
			})
			setLlm(saved)
			setLlmForm((f) => ({ ...f, api_key: "" }))
			const result = await probeLlmModels()
			setModelsInfo(result)
			if (result.models.length > 0) setModels(result.models)
		} catch (err) {
			setModelsInfo({
				ok: false,
				models: [],
				count: 0,
				base_url: llmForm.base_url,
				error: errText(err),
				hint: "探测失败不影响开局，直接手填模型名即可。",
			})
		} finally {
			setModelsBusy(false)
		}
	}, [llmForm.base_url, llmForm.api_key])

	/** 只读缓存，不打兼容接口。 */
	const handleLoadCachedModels = useCallback(async () => {
		setModelsBusy(true)
		try {
			const result = await getCachedLlmModels()
			setModelsInfo(result)
			setModels(result.models)
		} catch (err) {
			setError(errText(err))
		} finally {
			setModelsBusy(false)
		}
	}, [])

	const toggleModelInPool = useCallback((name: string) => {
		setModelPool((pool) => (pool.includes(name) ? pool.filter((m) => m !== name) : [...pool, name]))
	}, [])

	/**
	 * v1.19：先把当前的模型池 / 分配模式落盘，再拉一份分配预览。
	 * 不先保存的话，后端拿到的还是旧配置，预览会误导用户以为“随机没生效”。
	 * 预览用的国家 ID 按当前生成参数构造，仅用于展示发牌分布。
	 */
	const handlePreviewAssignment = useCallback(async () => {
		setAssignBusy(true)
		setError(null)
		try {
			await saveLlmSettings({ model_pool: modelPool, model_assignment_mode: assignMode })
			const count = Math.max(params.countryCountMin, params.countryCountMax)
			const ids = Array.from({ length: count }, (_, i) => `c${i + 1}`)
			setAssignPreview(await previewModelAssignment(ids, params.seed))
		} catch (err) {
			setError(errText(err))
		} finally {
			setAssignBusy(false)
		}
	}, [modelPool, assignMode, params.countryCountMin, params.countryCountMax, params.seed])

	const handleTestLlm = useCallback(async () => {
		setProbing(true)
		setProbe(null)
		try {
			setProbe(await testLlmSettings())
		} catch (err) {
			setProbe({ ok: false, base_url: llmForm.base_url, model: llmForm.model, error: errText(err) })
		} finally {
			setProbing(false)
		}
	}, [llmForm.base_url, llmForm.model])

		return (
			<div className="world-setup">
				<header className="world-setup__header">
					<div>
						<span className="world-setup__kicker">WORLD FORGE · 战略沙盘</span>
						<h1>创建你的战争世界</h1>
						<p>配置智能体、塑造大陆，然后进入实时战略观察台。</p>
					</div>
				{onClose ? (
					<button type="button" onClick={onClose} className="btn">
						返回观察台
					</button>
				) : null}
			</header>

			{error ? <p className="world-setup__error">{error}</p> : null}
			{notice ? <p className="world-setup__notice">{notice}</p> : null}

			<section className="world-setup__card">
				<h2>1. LLM 接入（必填，否则回合会降级为无 LLM 的 HOLD）</h2>
				<div className="world-setup__grid">
					<label>
						Base URL
						<input
							value={llmForm.base_url}
							onChange={(e) => setLlmForm((f) => ({ ...f, base_url: e.target.value }))}
							placeholder="https://api.openai.com/v1"
						/>
					</label>
					<label>
						API Key
						<input
							type="password"
							value={llmForm.api_key}
							onChange={(e) => setLlmForm((f) => ({ ...f, api_key: e.target.value }))}
							placeholder={llm?.api_key_set ? `已设置（${llm.api_key_preview}），留空不改` : "sk-..."}
						/>
					</label>
					{/* v1.19：模型不再手填。候选一律来自“探测模型”（§15.1），
					    未探测到时给出指引而不是让用户凭记忆敲模型名。 */}
					<label>
						模型{models.length > 0 ? `（已探测到 ${models.length} 个可选）` : "（请先点“探测模型”）"}
						<select
							value={models.includes(llmForm.model) ? llmForm.model : ""}
							disabled={models.length === 0}
							onChange={(e) => {
								const picked = e.target.value
								if (picked) setLlmForm((f) => ({ ...f, model: picked }))
							}}
						>
							<option value="">{models.length > 0 ? "— 从探测结果中选择 —" : "— 尚未探测到模型 —"}</option>
							{models.map((m) => (
								<option key={m} value={m}>
									{m}
								</option>
							))}
						</select>
						{llmForm.model ? (
							<span className="world-setup__hint">当前生效：{llmForm.model}</span>
						) : null}
					</label>
					<label>
						温度 {llmForm.temperature.toFixed(2)}（兼容接口不支持采样参数时自动省略）
						<input
							type="range"
							min={0}
							max={1.5}
							step={0.05}
							value={llmForm.temperature}
							onChange={(e) => setLlmForm((f) => ({ ...f, temperature: Number(e.target.value) }))}
						/>
					</label>
				</div>
				<div className="world-setup__actions">
					<button type="button" className="btn btn--primary" disabled={busy} onClick={handleSaveLlm}>
						保存设置
					</button>
					<button type="button" className="btn" disabled={probing} onClick={handleTestLlm}>
						{probing ? "探测中…" : "测试连接"}
					</button>
					<button type="button" className="btn" disabled={modelsBusy} onClick={handleProbeModels}>
						{modelsBusy ? "探测中…" : "探测模型"}
					</button>
					<button type="button" className="btn" disabled={modelsBusy} onClick={handleLoadCachedModels}>
						用上次探测结果
					</button>
				</div>
				{probe ? (
					<p className={probe.ok ? "world-setup__notice" : "world-setup__error"}>
						{probe.ok
							? `连通：${probe.model} @ ${probe.base_url}，${probe.latency_ms ?? "?"} ms，返回“${probe.sample ?? ""}”`
							: `不通（${probe.error_type ?? "Error"}）：${probe.error ?? "未知错误"}`}
					</p>
				) : null}

				{/* §15.1 模型探测结果：失败只是拿不到候选，不是错误，因此用中性提示而非报错色。 */}
				{modelsInfo ? (
					<p className="world-setup__notice">
						{modelsInfo.ok
							? `模型探测成功：${modelsInfo.count} 个可用模型 @ ${modelsInfo.base_url}${modelsInfo.hint ? `（${modelsInfo.hint}）` : ""}`
							: `未能获取模型列表（${modelsInfo.error_type ?? "Error"}）：${modelsInfo.error ?? "未知错误"}。${modelsInfo.hint ?? ""}`}
					</p>
				) : null}
			</section>

			<section className="world-setup__card">
				<h2>2. 各国模型分配（§6.6，选填）</h2>
				<p className="world-setup__hint">
					固定：所有国家共用上面那个模型。随机：从下面的模型池里按世界种子确定性发牌，
					任意两个模型的使用国数相差不超过 1；同一种子 + 同一批国家永远得到同一套分配，便于复现对比实验。
				</p>
				<div className="world-setup__actions">
					<label>
						<input
							type="radio"
							name="model-assignment-mode"
							checked={assignMode === "fixed"}
							onChange={() => setAssignMode("fixed")}
						/>{" "}
						固定（全部国家用同一模型）
					</label>
					<label>
						<input
							type="radio"
							name="model-assignment-mode"
							checked={assignMode === "random"}
							onChange={() => setAssignMode("random")}
						/>{" "}
						随机（从模型池发牌）
					</label>
				</div>
				{models.length > 0 ? (
					<div className="world-setup__model-pool">
						{models.map((m) => (
							<label key={m}>
								<input
									type="checkbox"
									checked={modelPool.includes(m)}
									onChange={() => toggleModelInPool(m)}
								/>{" "}
								{m}
							</label>
						))}
					</div>
				) : null}
				{assignMode === "random" && modelPool.length === 0 ? (
					<p className="world-setup__error">模型池为空（先点“探测模型”再勾选），随机模式会自动回退为“全部用同一模型”。</p>
				) : null}
				<div className="world-setup__actions">
					<button type="button" className="btn btn--primary" disabled={busy} onClick={handleSaveLlm}>
						保存模型分配
					</button>
					<button type="button" className="btn" disabled={assignBusy} onClick={handlePreviewAssignment}>
						{assignBusy ? "预览中…" : "预览分配结果"}
					</button>
				</div>
				{assignPreview ? (
					<div className="world-setup__assign-preview">
						<p className="world-setup__notice">
							当前模式：{assignPreview.mode === "random" ? "随机发牌" : "固定"}（种子 {assignPreview.seed ?? "无"}），
							实际用到 {Object.keys(assignPreview.counts).length} 个模型。
						</p>
						<ul>
							{Object.entries(assignPreview.assignment).map(([cid, model]) => (
								<li key={cid}>
									{cid} → {model}
								</li>
							))}
						</ul>
					</div>
				) : null}
			</section>

			<section className="world-setup__card">
				<h2>3. 生成新世界（全在前端完成）</h2>
				<div className="world-setup__grid">
					<label>
						世界名称
						<input value={params.name} onChange={(e) => setParams((p) => ({ ...p, name: e.target.value }))} />
					</label>
					<label>
						国家数 {params.countryCountMin === params.countryCountMax ? `${params.countryCountMin}` : `${params.countryCountMin}–${params.countryCountMax}`}
						<DualRangeSlider
							label="国家数"
							min={2}
							max={8}
							step={1}
							valueMin={params.countryCountMin}
							valueMax={params.countryCountMax}
							onChange={(lo, hi) => setParams((p) => ({ ...p, countryCountMin: lo, countryCountMax: hi }))}
						/>
					</label>
					<label>
						每国地区数 {params.regionsPerCountryMin === params.regionsPerCountryMax ? `${params.regionsPerCountryMin}` : `${params.regionsPerCountryMin}–${params.regionsPerCountryMax}`}
						<DualRangeSlider
							label="每国地区数"
							min={2}
							max={6}
							step={1}
							valueMin={params.regionsPerCountryMin}
							valueMax={params.regionsPerCountryMax}
							onChange={(lo, hi) => setParams((p) => ({ ...p, regionsPerCountryMin: lo, regionsPerCountryMax: hi }))}
						/>
					</label>
					<label>
						回合上限 {params.maxTurns}
						<input
							type="range"
							min={1}
							max={50}
							step={1}
							value={params.maxTurns}
							onChange={(e) => setParams((p) => ({ ...p, maxTurns: Number(e.target.value) }))}
						/>
					</label>
					<div className="world-setup__version-controls" aria-label="第二版能力开关">
						<div className="world-setup__version-heading">
							<div>
								<span>VERSION 2</span>
								<strong>新世界能力</strong>
							</div>
							<small>默认全开 · 可按需回退</small>
						</div>
						<label className="world-setup__version-control">
							<span className="world-setup__version-copy">
								<span className="world-setup__version-step">第一步</span>
								<strong>启用五席朝廷</strong>
								<small>军务、财政、外务、内政与君主分波议政，启用任期、信任与朝议纪要。</small>
							</span>
							<span className="world-setup__switch-control">
								<input
									type="checkbox"
									role="switch"
									aria-label="启用第二版第一步五席朝廷"
									checked={params.v2Step1Enabled}
									onChange={(e) => {
										const enabled = e.target.checked
										setParams((prev) => ({
											...prev,
											v2Step1Enabled: enabled,
											v2Step2Enabled: enabled ? prev.v2Step2Enabled : false,
										}))
									}}
								/>
								<span className="world-setup__switch-track" aria-hidden="true" />
							</span>
						</label>
						<label className={`world-setup__version-control${params.v2Step1Enabled ? "" : " world-setup__version-control--disabled"}`}>
							<span className="world-setup__version-copy">
								<span className="world-setup__version-step">第二步</span>
								<strong>启用完整文明层</strong>
								<small>人口、建设、科技与时代、贸易与封锁、地格价值、国策、朝愿和历史账全部开启。</small>
							</span>
							<span className="world-setup__switch-control">
								<input
									type="checkbox"
									role="switch"
									aria-label="启用第二版第二步完整文明层"
									checked={params.v2Step1Enabled && params.v2Step2Enabled}
									disabled={!params.v2Step1Enabled}
									onChange={(e) => {
										const enabled = e.target.checked
										setParams((prev) => ({
											...prev,
											v2Step2Enabled: prev.v2Step1Enabled && enabled,
										}))
									}}
								/>
								<span className="world-setup__switch-track" aria-hidden="true" />
							</span>
						</label>
						<p className="world-setup__version-status" role="status">
							{!params.v2Step1Enabled
								? "兼容模式：五席朝廷与文明层均关闭。"
								: params.v2Step2Enabled
									? `完整第二版：两步均已开启${params.maxTurns < 50 ? `；当前 ${params.maxTurns} 回合，长期时代与朝愿链路建议设为 50 回合。` : "；50 回合长期链路已就绪。"}`
									: "第二版第一步：五席朝廷开启；文明层保持关闭。"}
						</p>
					</div>
					<label>
						侵略倾向 {params.aggressionMin === params.aggressionMax ? params.aggressionMin.toFixed(2) : `${params.aggressionMin.toFixed(2)}–${params.aggressionMax.toFixed(2)}`}
						<DualRangeSlider
							label="侵略倾向"
							min={0}
							max={1}
							step={0.05}
							valueMin={params.aggressionMin}
							valueMax={params.aggressionMax}
							onChange={(lo, hi) => setParams((p) => ({ ...p, aggressionMin: lo, aggressionMax: hi }))}
						/>
					</label>
					{/* v1.37：风险偏好 / 守诺倾向各自一条区间条。旧版本这两个数值
					    都是从侵略倾向算出来的（风险偏好＝世界级侵略基调×0.6 + 噪声，
					    守诺倾向＝0.9 − 侵略倾向×0.5），无法单独设定。 */}
					<label>
						风险偏好 {params.riskToleranceMin === params.riskToleranceMax ? params.riskToleranceMin.toFixed(2) : `${params.riskToleranceMin.toFixed(2)}–${params.riskToleranceMax.toFixed(2)}`}
						<DualRangeSlider
							label="风险偏好"
							min={0}
							max={1}
							step={0.05}
							valueMin={params.riskToleranceMin}
							valueMax={params.riskToleranceMax}
							onChange={(lo, hi) => setParams((p) => ({ ...p, riskToleranceMin: lo, riskToleranceMax: hi }))}
						/>
					</label>
					<label>
						守诺倾向 {params.honorCommitmentsMin === params.honorCommitmentsMax ? params.honorCommitmentsMin.toFixed(2) : `${params.honorCommitmentsMin.toFixed(2)}–${params.honorCommitmentsMax.toFixed(2)}`}
						<DualRangeSlider
							label="守诺倾向"
							min={0}
							max={1}
							step={0.05}
							valueMin={params.honorCommitmentsMin}
							valueMax={params.honorCommitmentsMax}
							onChange={(lo, hi) => setParams((p) => ({ ...p, honorCommitmentsMin: lo, honorCommitmentsMax: hi }))}
						/>
					</label>
					<label>
						世界外形
						<select
							value={params.worldShape}
							onChange={(e) => setParams((prev) => ({ ...prev, worldShape: e.target.value as WorldShape }))}
						>
							{WORLD_SHAPES.map((shape) => (
								<option key={shape.id} value={shape.id}>
									{shape.label}（{shape.hint}）
								</option>
							))}
						</select>
					</label>
					<label>
						陆地占比 {Math.round(params.landFillRatio * 100)}%（越低海越多、外形越碎）
						<input
							type="range"
							min={MIN_LAND_FILL_RATIO}
							max={MAX_LAND_FILL_RATIO}
							step={0.05}
							value={params.landFillRatio}
							onChange={(e) => setParams((prev) => ({ ...prev, landFillRatio: Number(e.target.value) }))}
						/>
					</label>
					{/* v1.36：幕僚建言开关。默认关闭——两份清单对所有国家逐字相同，
					    容易把各国决策拉向同一套“模范答案”；关后模型只靠人格与局势自行判断。 */}
					<label className="world-setup__check">
						<input
							type="checkbox"
							checked={params.advisoriesEnabled}
							onChange={(e) => setParams((prev) => ({ ...prev, advisoriesEnabled: e.target.checked }))}
						/>
						开启幕僚建言
						<span className="world-setup__hint">
							{params.advisoriesEnabled
								? "提示词将包含【幕僚建言】与【幕僚告诫】（各 7 条，所有国家相同）"
								: "已关闭：两段建言连标题一起不写进提示词"}
						</span>
					</label>
					<label>
						随机种子
						<input
							type="number"
							value={params.seed}
							onChange={(e) => setParams((p) => ({ ...p, seed: Number(e.target.value) }))}
						/>
					</label>
				</div>
				<p className="world-setup__hint">
					将生成 {preview.countriesMin === preview.countriesMax ? `${preview.countriesMin}` : `${preview.countriesMin}–${preview.countriesMax}`} 个国家、
					{preview.regionsMin === preview.regionsMax ? `${preview.regionsMin}` : `${preview.regionsMin}–${preview.regionsMax}`} 个地区（区间内随机取值，网格相邻，首都带 1 级要塞）；世界外形为{WORLD_SHAPES.find((shape) => shape.id === params.worldShape)?.label ?? ""}，陆地约占包围盒 {Math.round(params.landFillRatio * 100)}%（海岸线随机破碎，带海湾与地峡，但陆地保证全连通）。
				</p>
				<div className="world-setup__actions">
					<button type="button" className="btn btn--primary" disabled={busy} onClick={handleCreateGenerated}>
						{busy ? "创建中…" : "生成并进入世界"}
					</button>
					<button
						type="button"
						className="btn"
						onClick={() => setParams((p) => ({ ...p, seed: Math.floor(Math.random() * 99999999) }))}
					>
						换一个种子
					</button>
				</div>
			</section>

				<section className="world-setup__card">
					<h2>3.5 预设布局（六边形生成，§25.7）</h2>
					<p className="world-setup__hint">
						固定种子的六边形开局方案，每次点击都会复现相同的世界；经典默认布局仍在下方“内置模板”中提供。
					</p>
					<p className="world-setup__hint">
						<b>人格 A/B 对照：</b>先新建 A 并固定模型配置推进 1 回合、导出语料；再回到本页新建 B，以完全相同配置推进 1 回合。两份预设共享世界与种子，只改变 Asteria 的在任财政大臣人格。
					</p>
					<ul className="world-setup__list">
					{HEX_PRESETS.map((preset) => (
						<li key={preset.id}>
							<span>{preset.label}</span>
							<button
								type="button"
								className="btn"
								disabled={presetBusyId === preset.id}
								onClick={() => void handleCreatePreset(preset)}
							>
								{presetBusyId === preset.id ? "创建中…" : "使用该布局"}
							</button>
						</li>
					))}
						{SERVER_YAML_PRESETS.map((preset) => (
							<li key={preset.id}>
								<span>{preset.label}</span>
								<button
									type="button"
									className="btn"
									disabled={presetBusyId === preset.id}
									onClick={() => void handleCreateServerYamlPreset(preset)}
								>
									{presetBusyId === preset.id ? "创建中…" : "使用该布局"}
								</button>
							</li>
						))}
					</ul>
				</section>

			<section className="world-setup__card">
				<h2>4. 内置模板（可在页面上直接改 YAML）</h2>
				{templates.length === 0 ? (
					<p className="world-setup__hint">未发现内置模板。</p>
				) : (
					<ul className="world-setup__list">
						{templates.map((tpl) => (
							<li key={tpl.file_id}>
								<span>
									<strong>{tpl.name}</strong>（{tpl.country_count} 国 / {tpl.region_count} 地区）
								</span>
								<button type="button" className="btn" disabled={busy} onClick={() => void handleLoadTemplate(tpl.file_id)}>
									载入编辑
								</button>
							</li>
						))}
					</ul>
				)}
				{yamlOpen ? (
					<>
						<textarea
							className="world-setup__yaml"
							value={yamlText}
							onChange={(e) => setYamlText(e.target.value)}
							rows={14}
							spellCheck={false}
						/>
						<div className="world-setup__actions">
							<button type="button" className="btn btn--primary" disabled={busy} onClick={handleCreateFromYaml}>
								用这份 YAML 创建世界
							</button>
							<button type="button" className="btn" onClick={() => setYamlOpen(false)}>
								收起
							</button>
						</div>
					</>
				) : null}
			</section>

			<section className="world-setup__card">
				<h2>5. 继续或删除已有世界</h2>
				<p className="world-setup__hint">删除后该世界的回合、事件、战斗与 AI 决策记录全部永久消失，无法恢复。</p>
				{deleteNotice ? (
					<p className="world-setup__hint" role="status">
						{deleteNotice}
					</p>
				) : null}
				{sims.length === 0 ? (
					<p className="world-setup__hint">暂无已创建的模拟。</p>
				) : (
					<ul className="world-setup__list">
						{sims.map((sim, i) => (
							<li key={sim.id}>
								<span>
									<strong>{worldTitle(sim.scenarioId, i + 1)}</strong> · 回合 {sim.turn}/{sim.maxTurns} ·{" "}
									{simulationStatusLabel(sim.status)}
								</span>
								<button type="button" className="btn" onClick={() => onEnterSimulation(sim.id)}>
									进入
								</button>
								<button
									type="button"
									className="btn btn--danger"
									disabled={deletingId === sim.id}
									title="永久删除这个世界及其全部历史"
									onClick={() => void handleDeleteSimulation(sim)}
								>
									{deletingId === sim.id ? "删除中…" : "删除"}
								</button>
							</li>
						))}
					</ul>
				)}
			</section>
		</div>
	)
}

export default WorldSetup
