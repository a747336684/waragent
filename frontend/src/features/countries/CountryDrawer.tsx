/**
 * CountryDrawer：概览/领导者/外交/军事/记忆五标签（§3.4/§11.4）。
 *
 * Step 13：该接口已支持 viewpoint_country_id 并在服务端裁剪他国精确数值；本组件仍保留前端拦截作为纵深防御。
 *
 * 硬约束：国家视角下查看他国时不调用 GET /countries/{id} 详情接口（历史上该接口不区分“查看自己还是他国”，
 * 会返回精确数值），只用花名册已投影的档位词，避免泄露他国精确数值与秘密消息（§11.25/§3.4）。
 * 秘密通信（is_secret 提案）仅 GOD_VIEW 展示。记忆标签：长期目标可展示，长期记忆条目暂无可查询接口
 * （country_memories 仅有 DDL、尚未接入持久化写入，见 STEP_11_REPORT.md 遗留项），本组件如实告知而非编造。
 */
import { useEffect, useState, type KeyboardEvent } from "react"
import type {
	AgentCallProjection,
	CountryDetail,
	CountryProjection,
	CourtMinuteProjection,
	CourtStateProjection,
	Viewpoint,
} from "../../types"
import { getCountryDetail } from "../../api/client"
import { CourtMinutesPanel } from "./CourtMinutesPanel"
import { useDialogFocusTrap } from "../../hooks/useDialogFocusTrap"
import {
	agentCallStatusLabel,
	entityName,
	governmentStatusLabel,
	militaryActionLabel,
	proposalStatusLabel,
	proposalTypeLabel,
	treatyLabel,
} from "../../i18n/labels"

// v1.40 UI：“概览”已上提到主区顶部的 CountrySummaryBar（选中国家即可直接看到数值），
// 本详情面只保留需要展开阅读的深度内容，避免两处重复展示同一批数字。
type TabKey = "leader" | "court" | "civ" | "diplomacy" | "military" | "memory"

const TAB_LABEL: Record<TabKey, string> = {
	leader: "领导者",
	court: "朝议",
	civ: "文明",
	diplomacy: "外交",
	military: "军事",
	memory: "记忆",
}
const TAB_KEYS = Object.keys(TAB_LABEL) as TabKey[]

function civTerm(term: { term: string; resolvedFrom: string } | undefined): string {
	if (!term) return "未载"
	return term.resolvedFrom === "LEXICON" ? term.term : `${term.term}（词典兜底）`
}

export type CountryDrawerProps = {
	simId: string
	countryId: string
	viewpoint: Viewpoint
	viewpointCountryId?: string
	projection: CountryProjection
	countryNames: Record<string, string>
	agentCall?: AgentCallProjection
	agentCallUnavailable?: boolean
	/** Commit 9：已归一化的朝议纪要（可含多国多回合，由面板自行过滤）。 */
	courtMinutes?: CourtMinuteProjection[]
	/** 本国五席当前状态。 */
	courtSeatState?: CourtStateProjection
	/** 朝议接口不可用时降级提示，不得阻断其他页签。 */
	courtUnavailable?: boolean
	/** 回放模式下固定的历史回合。 */
	replayTurn?: number
	onClose: () => void
}

export function CountryDrawer(props: CountryDrawerProps): JSX.Element {
	const { simId, countryId, viewpoint, viewpointCountryId, projection, countryNames, agentCall, agentCallUnavailable, courtMinutes, courtSeatState, courtUnavailable, replayTurn, onClose } = props
	const dialogRef = useDialogFocusTrap<HTMLElement>(onClose)
	const [tab, setTab] = useState<TabKey>("leader")
	const [detail, setDetail] = useState<CountryDetail | undefined>(undefined)
	const [error, setError] = useState<string | undefined>(undefined)

	// 硬约束：COUNTRY_VIEW 下查看他国时不请求详情接口。
	const restricted = viewpoint === "COUNTRY_VIEW" && countryId !== viewpointCountryId

	useEffect(() => {
		if (restricted) {
			setDetail(undefined)
			setError(undefined)
			return
		}
		let cancelled = false
		setDetail(undefined)
		setError(undefined)
		getCountryDetail(simId, countryId, viewpoint, viewpointCountryId)
			.then((d) => {
				if (!cancelled) setDetail(d)
			})
			.catch((err) => {
				if (!cancelled) setError(err instanceof Error ? err.message : "加载失败")
			})
		return () => {
			cancelled = true
		}
	}, [simId, countryId, viewpoint, viewpointCountryId, restricted])

	const nameFor = (id: string) => entityName(id, countryNames, "国家")
	const showSecrets = viewpoint === "GOD_VIEW"
	const onTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, key: TabKey) => {
		const current = TAB_KEYS.indexOf(key)
		let next = current
		if (event.key === "ArrowRight") next = (current + 1) % TAB_KEYS.length
		else if (event.key === "ArrowLeft") next = (current - 1 + TAB_KEYS.length) % TAB_KEYS.length
		else if (event.key === "Home") next = 0
		else if (event.key === "End") next = TAB_KEYS.length - 1
		else return
		event.preventDefault()
		const nextKey = TAB_KEYS[next]!
		setTab(nextKey)
		requestAnimationFrame(() => document.getElementById(`country-tab-${nextKey}`)?.focus())
	}

	return (
		<>
			{/* v1.41：真实遮罩层（以前用 ::before 伪元素，会盖在弹窗上方抢走点击）；点弹窗外即关闭。 */}
			<button type="button" className="drawer-backdrop" aria-label="关闭国家详情" tabIndex={-1} onClick={onClose} />
			<aside ref={dialogRef} tabIndex={-1} className="country-drawer" role="dialog" aria-modal="true" aria-label={`${projection.name}国家详情`}>
			<header className="country-drawer__header">
				<strong>{projection.name}</strong>
				<button className="drawer-close" type="button" onClick={onClose} aria-label="关闭国家详情" autoFocus>
					✕
				</button>
			</header>
			<nav className="country-drawer__tabs" role="tablist" aria-label="国家详情分类">
				{TAB_KEYS.map((k) => (
					<button id={`country-tab-${k}`} key={k} type="button" role="tab" aria-selected={tab === k} aria-controls={`country-panel-${k}`} tabIndex={tab === k ? 0 : -1} onKeyDown={(event) => onTabKeyDown(event, k)} onClick={() => setTab(k)}>
						{TAB_LABEL[k]}
					</button>
				))}
			</nav>
			{restricted && (
				<div id={`country-panel-${tab}`} role="tabpanel" aria-labelledby={`country-tab-${tab}`}>
					<p className="country-drawer__restricted">
						国家视角下仅可查看本国完整详情；其他国家仅展示花名册档位估计（财政 {projection.treasuryBand}／稳定{" "}
						{projection.stabilityBand}／疲劳 {projection.exhaustionBand}）。
					</p>
				</div>
			)}
			{/* 「朝议」页签不依赖 GET /countries/{id}：国家详情拿不到时纪要仍应可读。 */}
			{!restricted && tab === "court" && (
				<div
					id="country-panel-court"
					className="country-drawer__body"
					role="tabpanel"
					aria-labelledby="country-tab-court"
				>
					<CourtMinutesPanel
						countryId={countryId}
						countryName={projection.name}
						minutes={courtMinutes ?? []}
						seatState={courtSeatState}
						unavailable={courtUnavailable}
						replayTurn={replayTurn}
					/>
				</div>
			)}
			{!restricted && tab === "civ" && (
				<div id="country-panel-civ" className="country-drawer__body" role="tabpanel" aria-labelledby="country-tab-civ" data-testid="country-civ-panel">
					{!projection.civ ? <p>本局未开启文明规则包；沿用兼容模式。</p> : <div>
						<div className="country-drawer__quickfacts">
							<span>规则包 <b>{projection.civ.rulesetId ?? "未载"}</b></span>
							<span>时代 <b>{civTerm(projection.civ.eraTerm)}</b></span>
							<span>在建 <b>{projection.civ.worksQueuedCount ?? 0}</b> 项</span>
							<span>学政份额 <b>{projection.civ.researchShare === undefined ? "未拨" : `${Math.round(projection.civ.researchShare * 100)}%`}</b></span>
						</div>
						{projection.civ.cellSummary && <section><strong>国土经营</strong><p>实控 {projection.civ.cellSummary.cellCount} 格 · 人口 {projection.civ.cellSummary.population.toLocaleString()} · 设施 {projection.civ.cellSummary.facilityCount} 座</p></section>}
						<section>
							<strong>国策</strong>
							{(projection.civ.policyAxes ?? []).length === 0 ? <p>尚未建账</p> : <ul>{projection.civ.policyAxes!.map((axis) => <li key={axis.axisId}>{civTerm(axis.axisTerm)}：{civTerm(axis.optionTerm)}（上次改弦第 {axis.changedTurn} 回合）</li>)}</ul>}
						</section>
						<section>
							<strong>科技</strong>
							{(projection.civ.techs ?? []).length === 0 ? <p>尚无已研或在研项目</p> : <ul>{projection.civ.techs!.map((tech) => <li key={tech.techId}>{civTerm(tech.term)}：{tech.completed ? "已成" : tech.isFocus ? "在研" : "已投"}，{tech.progressPoints}{tech.costPoints === undefined ? "" : ` / ${tech.costPoints}`}</li>)}</ul>}
						</section>
						<section>
							<strong>营造</strong>
							{(projection.civ.worksQueue ?? []).length === 0 ? <p>队列为空</p> : <ul>{projection.civ.worksQueue!.map((work) => <li key={work.orderId}>{civTerm(work.facilityTerm)}@{work.cellKey || "未指格"} · {work.status} · 进度 {work.progress.toFixed(2)}{work.blockedReason ? ` · ${work.blockedReason}` : ""}</li>)}</ul>}
						</section>
						<section>
							<strong>史册功业</strong>
							{(projection.civ.legacies ?? []).length === 0 ? <p>尚无</p> : <ul>{projection.civ.legacies!.map((legacy) => <li key={`${legacy.legacyId}-${legacy.turn}`}>{civTerm(legacy.term)} · 第 {legacy.turn} 回合{legacy.note ? ` · ${legacy.note}` : ""}</li>)}</ul>}
							{projection.civ.reignGoalResult ? (
								<p>本朝之志：{projection.civ.reignGoalResult.goalId}（{projection.civ.reignGoalResult.fulfilled ? "已成" : "未竟"}；{projection.civ.reignGoalResult.metric} {projection.civ.reignGoalResult.actual} / {projection.civ.reignGoalResult.target}）</p>
							) : projection.civ.reignGoal ? (
								<p>本朝之志：{projection.civ.reignGoal.goalId || "未立"}（待终局判定）</p>
							) : null}
						</section>
						<section>
							<strong>列国旧账</strong>
							<p>共 {projection.civ.ledgerEntryCount ?? 0} 条</p>
							{(projection.civ.ledgerEntries ?? []).length > 0 && <ul>{projection.civ.ledgerEntries!.map((entry) => <li key={entry.entryId}>{entry.kind} · {entry.fromCountryId} → {entry.toCountryId} · 权重 {entry.weight.toFixed(2)}{entry.archived ? "（已归档）" : ""} · {entry.summary || entry.cause}</li>)}</ul>}
						</section>
						<section>
							<strong>商路与封锁</strong>
							{(projection.civ.tradeRoutes ?? []).length === 0 ? <p>暂无商路</p> : <ul>{projection.civ.tradeRoutes!.map((route) => <li key={route.routeId}>{route.pairKey} · {route.status} · 基值 {route.baseValue}{route.blockedBy.length ? ` · 封锁方 ${route.blockedBy.join("、")}` : ""}</li>)}</ul>}
							{(projection.civ.blockades ?? []).length > 0 && <p>本回合封锁标记：{projection.civ.blockades!.map((mark) => `${mark.routeId || "旧标记"}:${mark.cellKey}@${mark.byCountryId}`).join("、")}</p>}
						</section>
					</div>}
				</div>
			)}
			{!restricted && tab !== "court" && tab !== "civ" && error && <p className="country-drawer__error">{error}</p>}
			{!restricted && tab !== "court" && tab !== "civ" && !detail && !error && <p className="country-drawer__loading">加载中…</p>}
			{!restricted && tab !== "court" && tab !== "civ" && detail && (
				<div id={`country-panel-${tab}`} className="country-drawer__body" role="tabpanel" aria-labelledby={`country-tab-${tab}`}>
					{tab === "leader" && (
						<div>
							<div className="country-drawer__quickfacts">
								<span>政府状态 <b>{governmentStatusLabel(detail.governmentStatus)}</b></span>
								<span>外交声誉 <b>{detail.diplomaticReputationBand}</b></span>
								<span>参战 <b>{detail.warCount}</b> 场</span>
							</div>
							<dl>
								<div>
									<dt>外交风格</dt>
									<dd>{detail.personaDiplomaticStyle}</dd>
								</div>
								<div>
									<dt>风险偏好</dt>
									<dd>{detail.personaRiskTolerance.toFixed(2)} <span className="persona-band">{((v: number) => v < 0.25 ? "很低" : v < 0.45 ? "偏低" : v < 0.65 ? "中等" : v < 0.85 ? "较高" : "很高")(detail.personaRiskTolerance)}</span></dd>
								</div>
								<div>
									<dt>进攻性</dt>
									<dd>{detail.personaAggression.toFixed(2)} <span className="persona-band">{((v: number) => v < 0.25 ? "很低" : v < 0.45 ? "偏低" : v < 0.65 ? "中等" : v < 0.85 ? "较高" : "很高")(detail.personaAggression)}</span></dd>
								</div>
								<div>
									<dt>守信程度</dt>
									<dd>{detail.personaHonorCommitments.toFixed(2)} <span className="persona-band">{((v: number) => v < 0.25 ? "很低" : v < 0.45 ? "偏低" : v < 0.65 ? "中等" : v < 0.85 ? "较高" : "很高")(detail.personaHonorCommitments)}</span></dd>
								</div>
							</dl>
							<div className="country-drawer__goals">
								<strong>建议事项（各国一致）</strong>
								<ul>
									{detail.advisories.map((g, i) => (
										<li key={i}>{g}</li>
									))}
								</ul>
							</div>
							<div className="country-drawer__red-lines">
								<strong>不建议的事项（各国一致）</strong>
								<ul>
									{detail.discouragedActions.map((r, i) => (
										<li key={i}>{r}</li>
									))}
								</ul>
							</div>
							<section className="leader-decision" aria-label="本回合领导者决策">
								<header><strong>本回合决策</strong><span>{agentCallStatusLabel(agentCall?.status)}</span></header>
								{agentCall?.command ? <>
									<div className="leader-decision__statement"><span>局势判断</span><p>{agentCall.command.assessment || "未提供"}</p></div>
									<div className="leader-decision__statement"><span>战略目标</span><p>{agentCall.command.strategicGoal || "未提供"}</p></div>
									<dl><div><dt>正式军事命令</dt><dd>{militaryActionLabel(agentCall.command.military.action)}</dd></div><div><dt>目标</dt><dd>{agentCall.command.military.targetId ? entityName(agentCall.command.military.targetId, countryNames, "地区") : "无指定目标"}</dd></div><div><dt>投入比例</dt><dd>{agentCall.command.military.commitment !== undefined ? `${Math.round(agentCall.command.military.commitment * 100)}%` : "—"}</dd></div><div><dt>修复/降级</dt><dd>{agentCall.repairUsed ? "已修复" : agentCall.command.degraded ? "已降级" : "否"}</dd></div></dl>
									{agentCall.command.publicMessage && <blockquote>“{agentCall.command.publicMessage}”</blockquote>}
									<footer>耗时 {agentCall.latencyMs}ms · Token {agentCall.promptTokens + agentCall.completionTokens}</footer>
								</> : <p className="country-drawer__leader-note">{agentCallUnavailable ? "决策记录暂时无法加载；世界状态仍可正常查看。" : "本回合尚无已冻结的决策记录。"}</p>}
							</section>
						</div>
					)}
					{tab === "diplomacy" && (
						<div>
							<div className="country-drawer__agreements">
								<strong>条约与关系</strong>
								{detail.agreements.length === 0 ? (
									<p>暂无条约</p>
								) : (
									<ul>
										{detail.agreements.map((a) => (
											<li key={a.id}>
												{treatyLabel(a.type)}：{a.parties.map(nameFor).join("、")}
												{a.active ? "（生效中）" : "（已失效）"}
											</li>
										))}
									</ul>
								)}
							</div>
							<div className="country-drawer__proposals">
								<strong>待决与已处理提案</strong>
								{detail.proposals.filter((p) => showSecrets || !p.isSecret).length === 0 ? (
									<p>暂无可展示的提案</p>
								) : (
									<ul>
										{detail.proposals
											.filter((p) => showSecrets || !p.isSecret)
											.map((p) => (
												<li key={p.id}>
													{proposalTypeLabel(p.type)}：{nameFor(p.sender)} → {p.recipients.map(nameFor).join("、")}（
													{proposalStatusLabel(p.status)}）{p.isSecret ? "，秘密" : "，公开"}
												</li>
											))}
									</ul>
								)}
							</div>
						</div>
					)}
					{tab === "military" && (
						<div>
							<dl>
								<div>
									<dt>可用兵力</dt>
									<dd>{detail.manpowerAvailable ?? "—"}</dd>
								</div>
								<div>
									<dt>已动员兵力</dt>
									<dd>{detail.manpowerMobilized ?? "—"}</dd>
								</div>
								<div>
									<dt>军事素质</dt>
									<dd>{detail.militaryQuality.toFixed(2)} <span className="persona-band">{((v: number) => v < 0.25 ? "很低" : v < 0.45 ? "偏低" : v < 0.65 ? "中等" : v < 0.85 ? "较高" : "很高")(detail.militaryQuality)}</span></dd>
								</div>
								<div>
									<dt>后勤能力</dt>
									<dd>{detail.logisticsCapacity.toFixed(2)} <span className="persona-band">{((v: number) => v < 0.25 ? "很低" : v < 0.45 ? "偏低" : v < 0.65 ? "中等" : v < 0.85 ? "较高" : "很高")(detail.logisticsCapacity)}</span></dd>
								</div>
								<div>
									<dt>战备</dt>
									<dd>{detail.readiness.toFixed(2)} <span className="persona-band">{((v: number) => v < 0.25 ? "很低" : v < 0.45 ? "偏低" : v < 0.65 ? "中等" : v < 0.85 ? "较高" : "很高")(detail.readiness)}</span></dd>
								</div>
								<div>
									<dt>士气</dt>
									<dd>{detail.morale.toFixed(2)} <span className="persona-band">{((v: number) => v < 0.25 ? "很低" : v < 0.45 ? "偏低" : v < 0.65 ? "中等" : v < 0.85 ? "较高" : "很高")(detail.morale)}</span></dd>
								</div>
							</dl>
							<div className="country-drawer__fronts">
								<strong>前线部署</strong>
								{detail.fronts.length === 0 ? (
									<p>未参与任何前线</p>
								) : (
									<ul>
										{detail.fronts.map((f, idx) => (
											<li key={f.id}>
												前线 #{idx + 1}（{entityName(f.warId, countryNames, "战争")}）：部署 {f.deploymentByCountry[countryId] ?? "—"}，补给{" "}
												{f.supplyByCountry[countryId] ?? "—"}，掘壕 {f.entrenchmentByCountry[countryId] ?? "—"}
											</li>
										))}
									</ul>
								)}
							</div>
						</div>
					)}
					{tab === "memory" && (
						<div>
							<div className="country-drawer__goals">
								<strong>建议事项（全局统一，已完整下发给本国）</strong>
								<ul>
									{detail.advisories.map((g, i) => (
										<li key={i}>{g}</li>
									))}
								</ul>
							</div>
							<div className="country-drawer__red-lines">
								<strong>不建议的事项（全局统一，已完整下发给本国）</strong>
								<ul>
									{detail.discouragedActions.map((r, i) => (
										<li key={i}>{r}</li>
									))}
								</ul>
							</div>
							<p className="country-drawer__memory-note">
								长期记忆条目暂无可查询接口（country_memories 仅有建表、尚未接入持久化写入与读取，见 STEP_11_REPORT.md 遗留项，
								不在本步编造展示）。
							</p>
						</div>
					)}
				</div>
			)}
			</aside>
		</>
	)
}
