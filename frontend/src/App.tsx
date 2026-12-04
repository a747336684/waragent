/**
 * WarAgent 观察台主界面（步骤 10·11 · Package I+J）。
 *
 * 三区域（地图 / 国家列表 / 时间线）选择状态联动：统一由 useReducer(selectionReducer) 驱动。
 * 步骤 11（Package J）新增：战争详情抽屉（WarDrawer）、国家详情抽屉（CountryDrawer）、
 * 回放模式（?replay=<turn> 查询参数，复用已有的快照查询接口）。
 */
import { useEffect, useMemo, useReducer, useRef, useState } from "react"
import { Navigate, Route, Routes, useMatch, useNavigate, useParams, useSearchParams } from "react-router-dom"
import { WorldHeader } from "./components/WorldHeader"
import { TurnController } from "./components/TurnController"
import { Icon } from "./components/Icon"
import { WorldMap } from "./features/map/WorldMap"
import { CountryRoster } from "./features/countries/CountryRoster"
import { CountryDrawer } from "./features/countries/CountryDrawer"
import { WarDrawer } from "./features/wars/WarDrawer"
import { EventTimeline } from "./features/timeline/EventTimeline"
import { WorldSetup } from "./features/setup/WorldSetup"
import { useSimulationState } from "./hooks/useSimulationState"
import { selectionReducer, initialSelectionState } from "./hooks/useSelection"
import {
	advanceTurn,
	generateIdempotencyKey,
	pauseSimulation,
	startSimulation,
	ApiError,
	exportAgentCalls,
	exportDiagnostics,
	getLastTurnError,
	downloadTextFile,
} from "./api/client"
import { CountrySummaryBar } from "./features/countries/CountrySummaryBar"
import { terrainLabel, entityName } from "./i18n/labels"
import { deriveBattlesFromEvents } from "./api/normalize"
import type { EventFilters, Viewpoint } from "./types"

function SimulationView({ replay = false }: { replay?: boolean }): JSX.Element {
	const { id: simId = "" } = useParams()
	const navigate = useNavigate()
	const [searchParams] = useSearchParams()

	// §12 回放路由：/simulations/:id/replay?turn=N。turn 缺失或非法时按实时处理（不显示回放横幅）。
	const replayTurnRaw = replay ? searchParams.get("turn") : null
	const replayTurn = ((): number | undefined => {
		if (replayTurnRaw === null) return undefined
		const n = Number(replayTurnRaw)
		return Number.isInteger(n) && n >= 0 ? n : undefined
	})()

	// 国家 / 战争详情抽屉状态改由真实路由派生（§12），使深链、刷新、分享都能直达。
	const countryMatch = useMatch("/simulations/:id/countries/:countryId")
	const warMatch = useMatch("/simulations/:id/wars/:warId")
	const countryDrawerId = countryMatch?.params.countryId ?? undefined
	const warDrawerId = warMatch?.params.warId ?? undefined

	const [viewpoint, setViewpoint] = useState<Viewpoint>("GOD_VIEW")
	const [viewpointCountryId, setViewpointCountryId] = useState<string | undefined>(undefined)
	const [selection, dispatchSelection] = useReducer(selectionReducer, initialSelectionState)
	// v1.46：国家统揽条独立于地图/筛选的临时选中状态。用户一旦看过某国，
	// 即使随后清空地图选中或关闭详情，统揽条仍保留该国，不再突然消失。
	const [persistentSummary, setPersistentSummary] = useState<{ simId: string; countryId: string } | undefined>(undefined)
	const [busy, setBusy] = useState(false)
	const [toast, setToast] = useState<string | undefined>(undefined)
	const [setupOpen, setSetupOpen] = useState(false)
	const toastTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
	// 自动推演（“一直运行”）：开启后连续推进回合，直到终局 / 到达最大回合 / 出错 / 用户暂停。
	const [autoRun, setAutoRun] = useState(false)
	const autoRunRef = useRef(false)
	const busyRef = useRef(false)
	// v1.36：自定义推演回合数。点“自动推演”不再直接开跑，而是先弹框问推多少回合。
	// autoRunTarget 存的是目标回合号（绝对值），null = 不限，一直推到回合上限。
	const [autoRunDialogOpen, setAutoRunDialogOpen] = useState(false)
	const [autoRunInput, setAutoRunInput] = useState("")
	const [autoRunTarget, setAutoRunTarget] = useState<number | null>(null)
	const autoRunTargetRef = useRef<number | null>(null)
	// v1.36：回放进度条。拖动时先只动本地滑块，停下来短暂一会儿才真正切回合，
	// 否则每动 1px 都发一次快照请求，拖一下能打几十个请求。
	const [replaySlider, setReplaySlider] = useState<number | null>(null)
	const replayTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

	const openCountry = (countryId: string) => navigate(`/simulations/${simId}/countries/${countryId}`)
	const openWar = (warId: string) => navigate(`/simulations/${simId}/wars/${warId}`)
	const closeDrawer = () => navigate(`/simulations/${simId}`)

	const { state, events, agentCalls, agentCallsUnavailable, courtMinutes, courtStates, courtUnavailable, connected, currentPhase, error, simulation, refresh } = useSimulationState(
		simId,
		viewpoint,
		viewpointCountryId,
		replayTurn,
	)

	// 注意：stateRef 必须在 state 解构之后声明，否则命中块级变量暂时性死区（TDZ），
	// SimulationView 一挂载即抛 ReferenceError，导致创建世界后进不去主界面。
	const stateRef = useRef(state)

	const countryColors = useMemo(() => {
		const map: Record<string, { color: string; name: string }> = {}
		for (const c of state?.countries ?? []) map[c.id] = { color: c.color, name: c.name }
		return map
	}, [state])

	const countryNames = useMemo(() => {
		const map: Record<string, string> = {}
		for (const c of state?.countries ?? []) map[c.id] = c.name
		return map
	}, [state])

	const activeWars = useMemo(() => {
		return (state?.wars ?? []).filter((war) => war.status === "ACTIVE")
	}, [state])

	const battles = useMemo(
		() => (state ? deriveBattlesFromEvents(events, state.turn) : []),
		[events, state],
	)

	const [eventFilters, setEventFilters] = useState<EventFilters>({})

	const effectiveFilters: EventFilters = { ...eventFilters, countryId: selection.selectedCountryId, warId: warDrawerId ?? eventFilters.warId }
	const selectedRegion = state?.regions.find((region) => region.id === selection.selectedRegionId)
	// v1.18：当前选中的单格（旧快照无 hexCells 时永远为 undefined，界面自动回落到地区级）。
	const selectedCell = state?.hexCells.find((cell) => cell.key === selection.selectedCellKey)
	const selectedRegionEvents = selectedRegion
		? events.filter((event) => event.subjectIds.includes(selectedRegion.id)).sort((a, b) => b.turn - a.turn).slice(0, 3)
		: []

	const showToast = (message: string) => {
		setToast(message)
		if (toastTimer.current) clearTimeout(toastTimer.current)
		toastTimer.current = setTimeout(() => setToast(undefined), 4000)
	}

	useEffect(() => () => {
		if (toastTimer.current) clearTimeout(toastTimer.current)
		if (replayTimerRef.current) clearTimeout(replayTimerRef.current)
	}, [])

	// 让异步自动推演循环始终读到最新状态与开关，避免闭包读到旧回合号/旧开关。
	useEffect(() => {
		stateRef.current = state
	}, [state])
	useEffect(() => {
		autoRunRef.current = autoRun
	}, [autoRun])
	useEffect(() => {
		autoRunTargetRef.current = autoRunTarget
	}, [autoRunTarget])
	useEffect(() => {
		const nextCountryId = countryDrawerId ?? selection.selectedCountryId ?? viewpointCountryId
		if (nextCountryId) setPersistentSummary({ simId, countryId: nextCountryId })
	}, [simId, countryDrawerId, selection.selectedCountryId, viewpointCountryId])

	// v1.36：回放回合被其他入口（“查看”输入框、URL）改变时，把滑块拉回与它一致，
	// 否则滑块位置会停在上一次拖动的旧值上，与横幅显示的回合号对不上。
	useEffect(() => {
		setReplaySlider(replayTurn ?? null)
	}, [replayTurn])

	const replayInputRef = useRef<HTMLInputElement>(null)

	const setReplay = (turn: number | undefined) => {
		if (turn === undefined) {
			if (replayInputRef.current) replayInputRef.current.value = ""
			navigate(`/simulations/${simId}`)
		} else {
			navigate(`/simulations/${simId}/replay?turn=${turn}`)
		}
	}

	const handleSelectCountry = (countryId: string) => {
		dispatchSelection({ type: "SELECT_COUNTRY", countryId })
		openCountry(countryId)
	}

	const handleSelectRegion = (regionId: string) => {
		const region = state?.regions.find((r) => r.id === regionId)
		if (!region) return
		dispatchSelection({ type: "SELECT_REGION", regionId, controllerCountryId: region.controllerCountryId })
	}

	// v1.18：点击单个六边形格。格级选中同时带出所属地区与实控国，三区联动不变。
	const handleSelectCell = (cell: { key: string; regionId: string; controllerCountryId: string }) => {
		dispatchSelection({
			type: "SELECT_CELL",
			cellKey: cell.key,
			regionId: cell.regionId,
			controllerCountryId: cell.controllerCountryId,
		})
	}

	// 用途一（语料）：只导出模型输入/输出与必要元信息，用于事后分析不同模型的性格。
	const handleExportAiCalls = async (format: "text" | "jsonl" = "text") => {
		try {
			const body = await exportAgentCalls(simId, format)
			const stamp = new Date().toISOString().replace(/[:.]/g, "-")
			const ext = format === "jsonl" ? "jsonl" : "txt"
			downloadTextFile(`ai-replies-${simId}-${stamp}.${ext}`, body)
			showToast("已导出 AI 回复语料（模型输入 + 输出，不含错误日志）")
		} catch (err) {
			showToast(err instanceof ApiError ? `导出失败：${err.message}` : "导出失败，请检查后端连接")
		}
	}

	// 用途二（诊断）：回合失败堆栈 + 所有错误码/降级原因，用于定位程序 bug。
	const handleExportErrorLog = async () => {
		try {
			const body = await exportDiagnostics(simId, "text")
			const stamp = new Date().toISOString().replace(/[:.]/g, "-")
			downloadTextFile(`error-log-${simId}-${stamp}.txt`, body)
			const res = await getLastTurnError(simId)
			const e = res.last_turn_error
			showToast(
				e
					? `已导出错误日志；最近失败：${e.error_type}: ${e.message}`
					: "已导出错误日志（本进程暂未记录到回合失败）",
			)
		} catch (err) {
			showToast(err instanceof ApiError ? `导出失败：${err.message}` : "导出失败，请检查后端连接")
		}
	}

	// 推进单个回合；返回 true 表示成功推进（供自动推演循环判断是否继续）。
	// 读 stateRef 而非闭包 state，使自动推演循环每一步都拿到最新回合号。
	const runOneTurn = async (): Promise<boolean> => {
		const s = stateRef.current
		if (!s || busyRef.current || replayTurn !== undefined) return false
		busyRef.current = true
		setBusy(true)
		try {
			if (s.status === "CREATED" || s.status === "PAUSED") {
				await startSimulation(simId)
			}
			const result = await advanceTurn(simId, s.turn, generateIdempotencyKey())
			// LLM 透明度：只要本回合没有真正成功调用 LLM，就必须显式告知，不得静默跳回合。
			if (result.llm_enabled === false) {
				showToast(`回合 ${result.turn} 已结算，但未配置 LLM，全部国家走了降级 HOLD。请在“世界创建”里填写 LLM 接入。`)
			} else if ((result.llm_calls_degraded ?? 0) > 0) {
				const reason = result.llm_errors?.[0] ?? "未知原因"
				showToast(
					`回合 ${result.turn} 已结算：LLM 成功 ${result.llm_calls_ok ?? 0} / 降级 ${result.llm_calls_degraded}（${reason}）`,
				)
			} else {
				showToast(`回合 ${result.turn} 已结算：${result.llm_calls_ok ?? 0} 个国家由 LLM 决策`)
			}
			await refresh()
			return true
		} catch (err) {
			if (err instanceof ApiError && err.status === 409) {
				showToast("状态已变化，正在同步最新数据")
				await refresh()
			} else if (err instanceof ApiError) {
				showToast(`操作失败（${err.status}）：${err.message}`)
			} else {
				showToast("操作失败，请检查连接后重试")
			}
			return false
		} finally {
			busyRef.current = false
			setBusy(false)
			void refresh()
		}
	}

	const handleAdvance = () => {
		void runOneTurn()
	}

	// 自动推演开关：开启即连续推进；再次点击（“暂停”）停止循环并把后端置为 PAUSED。
	// 这也修好了旧“暂停”按钮形同虚设的问题——此前没有连续运行，暂停无从体现。
	// v1.36：弹框里确认回合数后才真正开跑。填的数超过剩余回合时自动夹到剩余值。
	const handleConfirmAutoRun = () => {
		const cur = stateRef.current
		if (!cur) return
		const limit = simulation?.maxTurns ?? cur.maxTurns
		const remain = Math.max(0, limit - cur.turn)
		if (remain <= 0) {
			setAutoRunDialogOpen(false)
			showToast("已到达回合上限，无法继续推演")
			return
		}
		const raw = Number(autoRunInput)
		if (!Number.isFinite(raw) || Math.floor(raw) < 1) {
			showToast("请填一个不小于 1 的整数回合数")
			return
		}
		const n = Math.min(Math.floor(raw), remain)
		setAutoRunTarget(cur.turn + n)
		autoRunTargetRef.current = cur.turn + n
		setAutoRunDialogOpen(false)
		setAutoRun(true)
		showToast(`开始推演 ${n} 个回合（至第 ${cur.turn + n} 回合），点“暂停”可随时停止`)
	}
	
	// v1.36：回放进度条拖动。拖动过程中只更新滑块位置，180ms 内没再动才真切回合，
	// 否则每动一点都发一次快照请求。
	const handleReplayScrub = (turn: number) => {
		setReplaySlider(turn)
		if (replayTimerRef.current) clearTimeout(replayTimerRef.current)
		replayTimerRef.current = setTimeout(() => setReplay(turn), 180)
	}
	
	const handleToggleAutoRun = async () => {
		if (replayTurn !== undefined) return
		if (autoRun) {
			setAutoRun(false)
			setAutoRunTarget(null)
			try {
				if (stateRef.current?.status === "RUNNING") {
					await pauseSimulation(simId)
				}
				showToast("已暂停自动推演")
				await refresh()
			} catch (err) {
				showToast(err instanceof Error ? `暂停失败：${err.message}` : "暂停失败，请重试")
			}
		} else {
			// v1.36：不再一点就无限往下跑，先弹框让用户填本次要推多少回合。
			const cur = stateRef.current
			const remain = cur ? Math.max(0, (simulation?.maxTurns ?? cur.maxTurns) - cur.turn) : 0
			setAutoRunInput(String(remain > 0 ? Math.min(5, remain) : 1))
			setAutoRunDialogOpen(true)
		}
	}

	// 自动推演驱动循环：每完成一个回合后延时再推进；开始处读 stateRef 判定终止条件。
	useEffect(() => {
		if (!autoRun || replayTurn !== undefined) return
		let cancelled = false
		let timer: ReturnType<typeof setTimeout> | undefined
		const AUTO_RUN_DELAY_MS = 1000
		const tick = async () => {
			if (cancelled || !autoRunRef.current) return
			const s = stateRef.current
			if (!s) {
				timer = setTimeout(() => void tick(), AUTO_RUN_DELAY_MS)
				return
			}
			if (s.status === "COMPLETED" || s.status === "FAILED") {
				setAutoRun(false)
				showToast("模拟已结束，自动推演停止")
				return
			}
			// 到达本次自定义目标回合就停，不再往下跑。
			const tgt = autoRunTargetRef.current
			if (tgt !== null && s.turn >= tgt) {
				setAutoRun(false)
				setAutoRunTarget(null)
				showToast(`已推演到第 ${s.turn} 回合，本次自定义推演结束`)
				return
			}
			if (s.turn >= s.maxTurns) {
				setAutoRun(false)
				showToast("已推进到最大回合，自动推进结束")
				return
			}
			const ok = await runOneTurn()
			if (cancelled || !autoRunRef.current) return
			if (!ok) {
				setAutoRun(false)
				return
			}
			timer = setTimeout(() => void tick(), AUTO_RUN_DELAY_MS)
		}
		void tick()
		return () => {
			cancelled = true
			if (timer) clearTimeout(timer)
		}
		// runOneTurn 只读 ref 与稳定引用，各次渲染行为一致，无需列入依赖。
		// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [autoRun, replayTurn])

	const enterSimulation = (nextSimId: string) => {
		setSetupOpen(false)
		navigate(`/simulations/${nextSimId}`)
	}

	// 没有世界，或用户主动打开创建面板时，直接在前端建世界（无需后端手写 YAML）。
	if (!simId) {
		return <Navigate to="/" replace />
	}
	if (setupOpen) {
		return (
			<main className="app app--setup">
				<WorldSetup
					onEnterSimulation={enterSimulation}
					onClose={() => setSetupOpen(false)}
				/>
			</main>
		)
	}

	if (!state) {
		return (
			<main className="app app--empty">
				<div className="empty-state"><span className="empty-state__icon" aria-hidden="true">◌</span><h1>{error ? "无法加载观察台" : "等待首个快照"}</h1><p>{error ?? "该回合数据尚未生成"}</p><button className="button button--primary" onClick={() => void refresh()}>重新加载</button></div>
			</main>
		)
	}

	const countryOptions = (state.countries ?? []).map((c) => ({ id: c.id, name: c.name }))
	const selectedCountryProjection = state.countries.find((c) => c.id === countryDrawerId)
	// v1.46：当前选中优先；没有临时选中时继续显示本世界最后看过的国家；
	// 首次进入则回落到国家视角对应国或国家列表第一项，保证统揽条始终存在。
	const rememberedSummaryCountryId = persistentSummary?.simId === simId ? persistentSummary.countryId : undefined
	const summaryCountryId = countryDrawerId
		?? selection.selectedCountryId
		?? rememberedSummaryCountryId
		?? (viewpoint === "COUNTRY_VIEW" ? viewpointCountryId : undefined)
		?? state.countries[0]?.id
	const summaryCountryProjection = state.countries.find((c) => c.id === summaryCountryId)
	const selectedCountryAgentCall = agentCalls.find((call) => call.countryId === countryDrawerId)

	return (
		<main className="app">
			<WorldHeader
				worldName="WarAgent 世界"
				turn={state.turn}
				maxTurns={simulation?.maxTurns ?? state.maxTurns}
				status={state.status}
				viewpoint={viewpoint}
				countryOptions={countryOptions}
				selectedCountryId={viewpointCountryId}
				onViewpointChange={(nextViewpoint, countryId) => {
					setViewpoint(nextViewpoint)
					setViewpointCountryId(countryId)
				}}
				connected={connected}
			/>
			{replayTurn !== undefined && (
				<div className="app__replay-banner" role="status">
					<div className="app__replay-banner-row">
						<Icon name="history" size={17} />
						<span>正在查看第 {replayTurn} 回合历史快照</span>
						<strong>只读模式</strong>
						<button type="button" onClick={() => setReplay(undefined)}>返回实时战场</button>
					</div>
					<div className="app__replay-scrub">
						<span className="app__replay-scrub-end">0</span>
						<input
							className="app__replay-slider"
							type="range"
							min={0}
							max={simulation?.turn ?? state.turn}
							step={1}
							value={replaySlider ?? replayTurn}
							aria-label={`回放进度：第 ${replaySlider ?? replayTurn} 回合，共 ${simulation?.turn ?? state.turn} 回合`}
							onChange={(e) => handleReplayScrub(Number(e.target.value))}
						/>
						<span className="app__replay-scrub-end">{simulation?.turn ?? state.turn}</span>
						<output className="app__replay-scrub-value">第 {replaySlider ?? replayTurn} 回合</output>
					</div>
				</div>
			)}
			<section className="app__command-deck" aria-label="战略指挥栏">
				<TurnController
					turn={state.turn}
					maxTurns={simulation?.maxTurns ?? state.maxTurns}
					status={state.status}
					currentPhase={currentPhase as never}
					busy={busy || replayTurn !== undefined}
					autoRun={autoRun}
					onAdvance={handleAdvance}
					onToggleAutoRun={() => void handleToggleAutoRun()}
				/>
				<div className="app__command-tools">
					<div className="app__replay-controls">
						<label className="app__replay-label" htmlFor="replay-turn-input">
							<Icon name="history" size={17} />
							<span>历史回放</span>
						</label>
						<input
							id="replay-turn-input"
							ref={replayInputRef}
							type="number"
							min={0}
							max={simulation?.turn ?? state.turn}
							placeholder={`0–${simulation?.turn ?? state.turn}`}
							aria-label={`历史回合号，0 到 ${simulation?.turn ?? state.turn}`}
							onKeyDown={(e) => {
								if (e.key === "Enter") {
									const n = Number((e.target as HTMLInputElement).value)
									if (Number.isInteger(n) && n >= 0 && n <= (simulation?.turn ?? state.turn)) setReplay(n)
								}
							}}
						/>
						<button className="button button--compact" type="button" onClick={(event) => {
							const input = event.currentTarget.previousElementSibling as HTMLInputElement | null
							const n = Number(input?.value)
							if (Number.isInteger(n) && n >= 0 && n <= (simulation?.turn ?? state.turn)) setReplay(n)
							else showToast("请输入有效的历史回合号")
						}} aria-label="查看指定回放回合">查看</button>
					</div>
					<span className="app__command-divider" aria-hidden="true" />
					<button type="button" className="btn app__settings-button" onClick={() => setSetupOpen(true)}>
						<Icon name="settings" size={17} />
						世界与模型
					</button>
					<details className="app__utility-menu">
						<summary className="btn app__utility-trigger">
							<Icon name="tools" size={17} />
							数据工具
						</summary>
						<div className="app__utility-popover">
							<span className="app__utility-title">导出与诊断</span>
							<button type="button" onClick={() => void handleExportAiCalls("text")}>
								<Icon name="download" size={16} />
								<span><strong>AI 回复语料</strong><small>模型输入与输出 · TXT</small></span>
							</button>
							<button type="button" onClick={() => void handleExportAiCalls("jsonl")}>
								<Icon name="download" size={16} />
								<span><strong>结构化语料</strong><small>用于脚本分析 · JSONL</small></span>
							</button>
							<button type="button" onClick={() => void handleExportErrorLog()}>
								<Icon name="activity" size={16} />
								<span><strong>错误诊断日志</strong><small>堆栈、错误码与降级原因</small></span>
							</button>
						</div>
					</details>
				</div>
			</section>
			{autoRunDialogOpen && (
				<div className="app__modal-backdrop" role="presentation" onClick={() => setAutoRunDialogOpen(false)}>
					<div
						className="app__modal"
						role="dialog"
						aria-modal="true"
						aria-labelledby="autorun-dialog-title"
						onClick={(e) => e.stopPropagation()}
					>
						<span className="app__modal-kicker">AUTO SIMULATION</span>
						<h3 className="app__modal-title" id="autorun-dialog-title">自定义推演回合数</h3>
						<p className="app__modal-hint">
							当前第 {state.turn} 回合，上限第 {(simulation?.maxTurns ?? state.maxTurns)} 回合，还可推演{" "}
							{Math.max(0, (simulation?.maxTurns ?? state.maxTurns) - state.turn)} 个回合。推演中可随时暂停。
						</p>
						<label className="app__modal-field" htmlFor="autorun-turns-input">本次推演回合数</label>
						<input
							id="autorun-turns-input"
							type="number"
							min={1}
							max={Math.max(1, (simulation?.maxTurns ?? state.maxTurns) - state.turn)}
							value={autoRunInput}
							autoFocus
							onChange={(e) => setAutoRunInput(e.target.value)}
							onKeyDown={(e) => {
								if (e.key === "Enter") handleConfirmAutoRun()
								if (e.key === "Escape") setAutoRunDialogOpen(false)
							}}
						/>
						<div className="app__modal-actions">
							<button className="button button--secondary" type="button" onClick={() => setAutoRunDialogOpen(false)}>取消</button>
							<button className="button button--primary" type="button" onClick={handleConfirmAutoRun}>开始推演</button>
						</div>
					</div>
				</div>
			)}
			{error && state && <div className="app__error-banner" role="alert">数据刷新失败：{error}。当前显示上次成功结果。<button type="button" onClick={() => void refresh()}>重试</button></div>}
			{toast && (
				<div className="app__toast" role="status">
					{toast}
				</div>
			)}
			{/* v1.40 UI：选中国家后，概览数值直接平铺在主区顶部，不再埋在右侧抽屉的“概览”标签里。*/}
			{summaryCountryProjection && (
				<CountrySummaryBar
					simId={simId}
					projection={summaryCountryProjection}
					viewpoint={viewpoint}
					viewpointCountryId={viewpointCountryId}
					onOpenDetail={() => openCountry(summaryCountryProjection.id)}
				/>
			)}
			<div className="app__body">
				<aside className="app__roster">
					<CountryRoster countries={state.countries} selectedId={selection.selectedCountryId} onSelect={handleSelectCountry} />
					{activeWars.length > 0 && (
						<div className="app__war-list">
							<strong>活跃战争</strong>
							<ul>
								{activeWars.map((war) => (
									<li key={war.id}>
										<button type="button" className="app__war-btn" onClick={() => openWar(war.id)}>
											<strong>{war.attackers.map((id) => entityName(id, countryNames, "国家")).join("、")}</strong>
											<span>对 {war.defenders.map((id) => entityName(id, countryNames, "国家")).join("、")}</span>
										</button>
									</li>
								))}
							</ul>
						</div>
					)}
				</aside>
				<section className="app__map">
					<header className="panel-heading panel-heading--map">
						<div><span className="panel-heading__eyebrow" aria-hidden="true">战场</span><h1>世界态势图</h1></div>
						<span className="panel-heading__count">{state.regions.length} 地区</span>
					</header>
					<WorldMap
						regions={state.regions}
						fronts={state.fronts}
						battles={battles}
						countryColors={countryColors}
						selectedId={selection.selectedRegionId}
						viewpoint={viewpoint}
						onSelect={handleSelectRegion}
						onClear={() => dispatchSelection({ type: "CLEAR" })}
						hexCells={state.hexCells}
						selectedCellKey={selection.selectedCellKey}
						onSelectCell={handleSelectCell}
					/>
					{/* v1.37 UI：点格子 / 地区后的详情不再压在地图下方，
					    而是作为浮层卡片停靠在地图右上（图例下方）。 */}
					{(selectedCell || selectedRegion) && <div className="map-inspector" aria-live="polite">
					{selectedCell && <section className="region-inspector cell-inspector" aria-label="选中格子详情">
						<div><span className="region-inspector__label">选中格子</span><strong>({selectedCell.q},{selectedCell.r})</strong></div>
						<dl>
							<div><dt>地形</dt><dd>{terrainLabel(selectedCell.terrain)}</dd></div>
							<div><dt>实控方</dt><dd>{entityName(selectedCell.controllerCountryId, countryNames, "国家")}</dd></div>
							<div><dt>法理归属</dt><dd>{entityName(selectedCell.ownerCountryId, countryNames, "国家")}</dd></div>
							<div><dt>驻军</dt><dd>{selectedCell.garrison !== undefined ? selectedCell.garrison.toLocaleString() : selectedCell.garrisonBand ?? "未知"}</dd></div>
							<div><dt>补给</dt><dd>{selectedCell.supplied ? "畅通" : "被切断"}</dd></div>
							<div><dt>首府格</dt><dd>{selectedCell.isRegionCapital ? "是" : "否"}</dd></div>
						</dl>
						<button type="button" aria-label="关闭格子详情" onClick={() => handleSelectRegion(selectedCell.regionId)}>×</button>
					</section>}
					{selectedRegion && <section className="region-inspector" aria-label="选中地区详情">
						<div><span className="region-inspector__label">选中地区</span><strong>{selectedRegion.name}</strong></div>
						<dl>
							<div><dt>控制方</dt><dd>{entityName(selectedRegion.controllerCountryId, countryNames, "国家")}</dd></div>
							<div><dt>法理归属</dt><dd>{entityName(selectedRegion.ownerCountryId, countryNames, "国家")}</dd></div>
							<div><dt>地形</dt><dd>{terrainLabel(selectedRegion.terrain)}</dd></div>
							<div><dt>要塞</dt><dd>Lv.{selectedRegion.fortificationLevel}</dd></div>
						</dl>
						{selectedRegionEvents.length > 0 && <div className="region-inspector__history"><strong>最近变化</strong>{selectedRegionEvents.map((event, i) => <span key={event.id}>{i > 0 && <span className="region-inspector__sep" aria-hidden="true"> · </span>}T{event.turn}：{event.description}</span>)}</div>}
						<button type="button" aria-label="关闭地区详情" onClick={() => dispatchSelection({ type: "CLEAR" })}>×</button>
					</section>}
					</div>}
				</section>
				<aside className="app__timeline">
					<EventTimeline events={events} filters={effectiveFilters} onFilterChange={setEventFilters} onClearCountry={() => dispatchSelection({ type: "CLEAR" })} currentTurn={state.turn} countryNames={countryNames} onOpenCountry={openCountry} onOpenWar={openWar} />
				</aside>
			</div>
			{countryDrawerId && selectedCountryProjection && (
				<CountryDrawer
					simId={simId}
					countryId={countryDrawerId}
					viewpoint={viewpoint}
					viewpointCountryId={viewpointCountryId}
					projection={selectedCountryProjection}
					countryNames={countryNames}
					agentCall={selectedCountryAgentCall}
					agentCallUnavailable={agentCallsUnavailable}
					courtMinutes={courtMinutes}
					courtSeatState={courtStates.find((c) => c.countryId === countryDrawerId)}
					courtUnavailable={courtUnavailable}
					replayTurn={replayTurn}
					onClose={closeDrawer}
				/>
			)}
			{warDrawerId && (
				<WarDrawer
					simId={simId}
					warId={warDrawerId}
					viewpoint={viewpoint}
					viewpointCountryId={viewpointCountryId}
					countryNames={countryNames}
					fronts={state.fronts}
					onClose={closeDrawer}
				/>
			)}
		</main>
	)
}

function HomeRoute(): JSX.Element {
	const navigate = useNavigate()
	return (
		<main className="app app--setup">
			<WorldSetup onEnterSimulation={(simId) => navigate(`/simulations/${simId}`)} />
		</main>
	)
}

/**
 * §12 路由表（四条真实路由，由 react-router-dom 驱动，取代旧的 ?sim=/?replay= 查询参数）：
 *   /                                      → 世界创建 / 选择已有世界（WorldSetup）
 *   /simulations/:id                       → 观察台主界面（地图 / 国家列表 / 时间线）
 *   /simulations/:id/countries/:countryId  → 国家详情（抽屉叠加在主界面之上）
 *   /simulations/:id/wars/:warId           → 战争详情（抽屉叠加在主界面之上）
 *   /simulations/:id/replay?turn=N         → 历史回合回放（只读快照）
 *
 * 国家 / 战争详情继续以抽屉形式呈现，但地址栏是真实、可分享、可刷新的深链；
 * countries/:countryId 与 wars/:warId 声明为 /simulations/:id 的子路由，
 * 仅用于让 URL 命中主界面（抽屉由 SimulationView 依据 useMatch 就地渲染）。
 */
export function App(): JSX.Element {
	return (
		<Routes>
			<Route path="/" element={<HomeRoute />} />
			<Route path="/simulations/:id" element={<SimulationView />}>
				<Route path="countries/:countryId" element={null} />
				<Route path="wars/:warId" element={null} />
			</Route>
			<Route path="/simulations/:id/replay" element={<SimulationView replay />} />
			<Route path="*" element={<Navigate to="/" replace />} />
		</Routes>
	)
}
