/**
 * CourtMinutesPanel：国家抽屉「朝议」页签（§12.1 固定五段 + §12.2 可见性）。
 *
 * 硬约束：
 * - 五段顺序固定，缺数据也要占位，不得因为为空而少一段（§12.1）。
 * - 只展示信任档位，不展示精确信任值、阈值真值与执念（§12.2 / D-83）。
 * - 不渲染原始提示词与原始模型回复；那些只出现在诊断接口（§12.2）。
 * - 回放模式读取对应历史回合，实时新纪要不混入（§16.2-12）。
 * - 颜色不是唯一状态表达：每个状态都同时给出文字（§17.3）。
 *
 * 本组件只做展示；排序、分段、徽标判定全部来自 courtView.ts，便于纯逻辑测试。
 */
import { useEffect, useMemo, useState } from "react"
import { MINISTER_SEATS } from "../../types"
import type {
	CourtMinuteProjection,
	CourtStateProjection,
	LineBreachProjection,
	MemoSummaryProjection,
} from "../../types"
import {
	COURT_MINUTE_SECTION_EMPTY_TEXT,
	advisoryLineTextsOf,
	availableMinuteTurns,
	buildCourtMinuteSections,
	filterMinutes,
	formatLimitValue,
	limitSourceNote,
	minuteBadges,
	pickMinute,
	seatBadges,
	sortMemoSummaries,
	trustDirectionSymbol,
} from "./courtView"
import type { CourtBadge, CourtMinuteSectionId } from "./courtView"
import {
	advisoryLineLabel,
	courtSeatLabel,
	deviationKindLabel,
	humanizeCode,
	lineStatusLabel,
	predictionStatusLabel,
	replacementReasonLabel,
	rulingDispositionLabel,
	seatOutcomeLabel,
} from "../../i18n/labels"

export type CourtMinutesPanelProps = {
	/** 当前查看的国家 id。 */
	countryId: string
	/** 当前国家的可读名称，用于空态文案。 */
	countryName: string
	/** 已归一化的纪要集合（可能包含多国多回合）。 */
	minutes: CourtMinuteProjection[]
	/** 该国五席当前状态；缺省时不渲染席位条。 */
	seatState?: CourtStateProjection
	/** 纪要接口不可用时降级提示。 */
	unavailable?: boolean
	/** 回放模式下固定的历史回合。 */
	replayTurn?: number
}

function BadgeRow({ badges }: { badges: CourtBadge[] }): JSX.Element | null {
	if (badges.length === 0) return null
	return (
		<span className="court-badges">
			{badges.map((b) => (
				<span key={b.key} className={`court-badge court-badge--${b.tone}`}>
					{b.label}
				</span>
			))}
		</span>
	)
}

function MemoCard({ memo }: { memo: MemoSummaryProjection }): JSX.Element {
	const sick = memo.outcome === "SICK"
	return (
		<article className={`court-memo${sick ? " court-memo--sick" : ""}`} tabIndex={0}>
			<header>
				<strong>{courtSeatLabel(memo.seat)}</strong>
				<span className="court-memo__outcome">{seatOutcomeLabel(memo.outcome)}</span>
				<span className="court-memo__urgency">
					急迫度 {memo.urgency !== undefined ? memo.urgency : "—"}
				</span>
				<BadgeRow badges={seatBadges(memo)} />
			</header>
			{sick ? (
				<p className="court-memo__sick">本席称病未奏，本回合不计入建言。</p>
			) : (
				<dl>
					<div>
						<dt>立场</dt>
						<dd>{memo.stance || "未提供"}</dd>
					</div>
					<div>
						<dt>判断</dt>
						<dd>{memo.assessment || "未提供"}</dd>
					</div>
					<div>
						<dt>上奏君主</dt>
						<dd>{memo.toMonarch || "未提供"}</dd>
					</div>
					<div>
						<dt>若不采纳</dt>
						<dd>{memo.riskIfIgnored || "未提供"}</dd>
					</div>
				</dl>
			)}
			{memo.requestOrLimitLines.length > 0 && (
				<ul className="court-memo__lines">
					{memo.requestOrLimitLines.map((line, i) => (
						<li key={i}>{line}</li>
					))}
				</ul>
			)}
			{memo.normalizationWarnings.length > 0 && (
				<ul className="court-memo__warnings">
					{memo.normalizationWarnings.map((w, i) => (
						<li key={i}>{w}</li>
					))}
				</ul>
			)}
		</article>
	)
}

function BreachList({
	title,
	breaches,
}: {
	title: string
	breaches: LineBreachProjection[]
}): JSX.Element {
	return (
		<div className="court-breach">
			<strong>{title}</strong>
			{breaches.length === 0 ? (
				<p className="court-empty">无</p>
			) : (
				<ul>
					{breaches.map((b, i) => (
						<li
							key={`${b.line}-${i}`}
							className={`court-breach__item court-breach__item--${b.status.toLowerCase()}`}
							tabIndex={0}
						>
							<span className="court-breach__line">{advisoryLineLabel(b.line)}</span>
							<span className="court-breach__status">{lineStatusLabel(b.status)}</span>
							<span className="court-breach__value">
								实际 {formatLimitValue(b.machineValue)} ／ 上限 {formatLimitValue(b.threshold)}
								{limitSourceNote(b.thresholdSource)}
							</span>
							{b.status === "OVER" && (
								<span className="court-breach__delta">超出 {formatLimitValue(b.delta)}</span>
							)}
						</li>
					))}
				</ul>
			)}
		</div>
	)
}

function SeatStateStrip({ state }: { state: CourtStateProjection }): JSX.Element {
	return (
		<div className="court-seats" aria-label="五席当前状态">
			{state.seats.map((seat) => (
				<div key={seat.seat} className="court-seat" tabIndex={0}>
					<strong>{courtSeatLabel(seat.seat)}</strong>
					<span className="court-seat__name">{seat.incumbentName || "—"}</span>
					<span className="court-seat__trust">信任 {seat.trustBand || "未知"}</span>
					<span className="court-seat__tenure">在任 {seat.tenureTurns} 回合</span>
					{seat.lastReadback && (
						<span className="court-seat__readback">
							上回合 {predictionStatusLabel(seat.lastReadback.status)}{" "}
							{trustDirectionSymbol(seat.lastReadback.trustDirection)}
						</span>
					)}
				</div>
			))}
		</div>
	)
}

export function CourtMinutesPanel(props: CourtMinutesPanelProps): JSX.Element {
	const { countryId, countryName, minutes, seatState, unavailable, replayTurn } = props
	const mine = useMemo(() => filterMinutes(minutes, { countryId }), [minutes, countryId])
	const turns = useMemo(() => availableMinuteTurns(mine), [mine])
	const defaultTurn =
		replayTurn !== undefined ? replayTurn : turns.length > 0 ? turns[turns.length - 1] : undefined
	const [selectedTurn, setSelectedTurn] = useState<number | undefined>(defaultTurn)

	useEffect(() => {
		// 切换国家或进出回放时回到默认回合，避免停留在上一国不存在的回合上。
		setSelectedTurn(defaultTurn)
	}, [countryId, replayTurn, defaultTurn])

	const minute = useMemo(
		() => pickMinute(mine, countryId, selectedTurn),
		[mine, countryId, selectedTurn],
	)

	const turnPicker = (
		<div className="court-panel__turn">
			<label htmlFor="court-turn-select">回合</label>
			<select
				id="court-turn-select"
				value={selectedTurn !== undefined ? String(selectedTurn) : ""}
				onChange={(e) => setSelectedTurn(Number(e.target.value))}
				disabled={replayTurn !== undefined || turns.length === 0}
			>
				{turns.map((t) => (
					<option key={t} value={String(t)}>
						第 {t} 回合
					</option>
				))}
			</select>
			{replayTurn !== undefined && (
				<span className="court-panel__replay">回放模式：固定在第 {replayTurn} 回合</span>
			)}
		</div>
	)

	if (unavailable) {
		return (
			<div className="court-panel court-panel--error">
				<p>朝议纪要暂时无法加载；世界状态与地图仍可正常查看。</p>
			</div>
		)
	}

	if (turns.length === 0) {
		return (
			<div className="court-panel court-panel--empty">
				<p>{countryName}尚无朝议纪要。朝议自第 1 回合结算后开始记录。</p>
			</div>
		)
	}

	if (!minute) {
		return (
			<div className="court-panel court-panel--empty">
				{turnPicker}
				<p>该回合没有 {countryName} 的朝议纪要。</p>
			</div>
		)
	}

	const sections = buildCourtMinuteSections(minute)
	const memos = sortMemoSummaries(minute.memoSummaries)
	const lineTexts = advisoryLineTextsOf(minute)

	function renderBody(id: CourtMinuteSectionId): JSX.Element {
		const m = minute as CourtMinuteProjection
		switch (id) {
			case "memos":
				return (
					<div className="court-memos">
						{memos.map((memo, i) => (
							<MemoCard key={`${memo.seat}-${i}`} memo={memo} />
						))}
					</div>
				)
			case "lines":
				return (
					<ul className="court-lines">
						{lineTexts.map((text, i) => (
							<li key={i} tabIndex={0}>
								{text}
							</li>
						))}
					</ul>
				)
			case "ruling":
				return (
					<div className="court-ruling">
						<ul className="court-ruling__dispositions">
							{MINISTER_SEATS.map((seat) => (
								<li key={seat} tabIndex={0}>
									<span>{courtSeatLabel(seat)}</span>
									<b>{rulingDispositionLabel(m.ruling.dispositions[seat])}</b>
								</li>
							))}
						</ul>
						<dl>
							<div>
								<dt>官方命令</dt>
								<dd>{m.ruling.officialCommandId || "未记录"}</dd>
							</div>
							<div>
								<dt>裁断理由</dt>
								<dd>
									{m.ruling.reason || "未说明"}
									{m.ruling.reasonTruncated ? "（已截断）" : ""}
								</dd>
							</div>
						</dl>
					</div>
				)
			case "deviations":
				return (
					<div className="court-deviations">
						{m.reignGoalResultLine && (
							<p className="court-reign-goal-result" tabIndex={0}>{m.reignGoalResultLine}</p>
						)}
						<BreachList title="预计越线" breaches={m.lineReport.projected} />
						<BreachList title="实际越线" breaches={m.lineReport.actual} />
						<div className="court-breach">
							<strong>阳奉阴违</strong>
							{m.deviations.length === 0 ? (
								<p className="court-empty">四席均照命执行。</p>
							) : (
								<ul>
									{m.deviations.map((d, i) => (
										<li
											key={`${d.seat}-${i}`}
											className={d.applied ? "court-deviation--applied" : "court-deviation--idle"}
											tabIndex={0}
										>
											<span>{courtSeatLabel(d.seat)}</span>
											<span>{deviationKindLabel(d.kind)}</span>
											<span>{d.applied ? "已生效" : d.triggered ? "已触发未生效" : "未触发"}</span>
											{d.applied && (
												<span className="court-deviation__delta">
													{d.before || "—"} → {d.after || "—"}
												</span>
											)}
											{d.reasonCode && (
												<span className="court-deviation__reason">{humanizeCode(d.reasonCode)}</span>
											)}
										</li>
									))}
								</ul>
							)}
						</div>
					</div>
				)
			case "readbacks":
				return (
					<div className="court-readbacks">
						{m.readbacks.length > 0 && (
							<ul className="court-readbacks__list">
								{m.readbacks.map((r, i) => (
									<li key={`${r.predictionId}-${i}`} tabIndex={0}>
										<span>{courtSeatLabel(r.seat)}</span>
										<b>{predictionStatusLabel(r.status)}</b>
										<span className="court-readback__trust">
											信任 {r.trustBeforeBand || "未知"} {trustDirectionSymbol(r.trustDirection)}{" "}
											{r.trustAfterBand || "未知"}
										</span>
										<span className="court-readback__evidence">证据 {r.evidenceEventIds.length} 条</span>
										{r.summary && <p className="court-readback__summary">{r.summary}</p>}
									</li>
								))}
							</ul>
						)}
						{m.replacements.length > 0 && (
							<ul className="court-replacements">
								{m.replacements.map((p, i) => (
									<li key={`${p.seat}-${i}`} tabIndex={0}>
										<span>{courtSeatLabel(p.seat)}</span>
										<b>{replacementReasonLabel(p.reason)}</b>
										<span>前任在任 {p.outgoingTenureTurns} 回合</span>
										{p.invalidatedPredictionIds.length > 0 && (
											<span>作废预测 {p.invalidatedPredictionIds.length} 条</span>
										)}
									</li>
								))}
							</ul>
						)}
					</div>
				)
			default:
				return <p className="court-empty">—</p>
		}
	}

	return (
		<div className="court-panel">
			<header className="court-panel__header">
				{turnPicker}
				<BadgeRow badges={minuteBadges(minute)} />
			</header>
			{seatState && <SeatStateStrip state={seatState} />}
			{sections.map((section) => (
				<section
					key={section.id}
					className="court-section"
					aria-labelledby={`court-section-${section.id}`}
				>
					<h4 id={`court-section-${section.id}`} tabIndex={0}>
						{section.title}
						<span className="court-section__count">{section.itemCount}</span>
					</h4>
					{section.empty ? (
						<p className="court-empty">{COURT_MINUTE_SECTION_EMPTY_TEXT[section.id]}</p>
					) : (
						renderBody(section.id)
					)}
				</section>
			))}
		</div>
	)
}
