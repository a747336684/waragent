/**
 * EventTimeline：本回合及历史事件，按域分类，支持国家/战争/事件类型筛选（§3.4 / §11.28）。
 *
 * v1.40 可读性改造：
 *   1. 按回合分组，每组一条“第 N 回合”分隔，不再是一长串平铺条目；
 *   2. 每条事件给图标 + 中文标题（事件类型）+ 叙事描述，参与方做成小标签；
 *   3. 关键数值（伤亡 / 变动量 / 投入烈度……）直接以芯片展示，
 *      标识符、随机种子之类工程字段只在“全部数值明细”里可展开；
 *   4. 回合推进 / 阶段变更 / 估算刷新这类记账事件默认不占版面，可一键展开。
 */
import { useState } from "react"
import type { EventFilters, EventProjection } from "../../types"
import {
	eventDomainLabel,
	eventIcon,
	filterEvents,
	groupEventsByTurn,
	humanizeEventType,
	impactChips,
	isRoutineEvent,
	sortEventsByTurnDescending,
	withoutRoutineEvents,
} from "./filters"
import { entityName, fieldLabel } from "../../i18n/labels"

/** 数值影响的值：实体 id 一律转为可读名称，不向用户展示原始标识符。 */
function impactValueText(key: string, value: unknown, countryNames: Record<string, string>): string {
	if (typeof value === "string" && /_id$|^war_|^region_|^front_/.test(key + "_id")) {
		const kind = key.includes("war") ? "战争" : key.includes("region") ? "地区" : key.includes("front") ? "前线" : "国家"
		return entityName(value, countryNames, kind as "国家" | "地区" | "战争" | "前线")
	}
	if (typeof value === "boolean") return value ? "是" : "否"
	if (typeof value === "object" && value !== null) return JSON.stringify(value)
	return String(value)
}

export type EventTimelineProps = {
	events: EventProjection[]
	filters: EventFilters
	onFilterChange: (filters: EventFilters) => void
	onClearCountry?: () => void
	currentTurn: number
	countryNames: Record<string, string>
	onOpenCountry?: (countryId: string) => void
	onOpenWar?: (warId: string) => void
}

const DOMAIN_OPTIONS: EventProjection["domain"][] = ["DIPLOMACY", "WAR", "ECONOMY", "DOMESTIC", "INTEL", "SYSTEM_ERROR"]

export function EventTimeline(props: EventTimelineProps): JSX.Element {
	const { events, filters, onFilterChange, onClearCountry, currentTurn, countryNames, onOpenCountry, onOpenWar } = props
	const [showAll, setShowAll] = useState(false)
	// v1.40：默认只看“大事”，记账类事件收起。
	const [showRoutine, setShowRoutine] = useState(false)
	const eventTypes = [...new Set(events.map((event) => event.type))].sort()
	const effectiveFilters = showAll ? filters : { ...filters, fromTurn: Math.max(filters.fromTurn ?? 0, currentTurn - 4) }
	const matched = sortEventsByTurnDescending(filterEvents(events, effectiveFilters))
	const visible = showRoutine ? matched : withoutRoutineEvents(matched)
	const routineHidden = matched.length - visible.length
	const groups = groupEventsByTurn(visible)

	return (
		<section className="event-timeline" aria-label="事件时间线">
			<header className="panel-heading">
				<div><span className="panel-heading__eyebrow" aria-hidden="true">动态</span><h2>事件时间线</h2></div>
				<div className="timeline-range" role="group" aria-label="时间范围">
					<button type="button" onClick={() => setShowAll(false)} aria-pressed={!showAll}>最近 5 回合</button>
					<button type="button" onClick={() => setShowAll(true)} aria-pressed={showAll}>全部</button>
				</div>
			</header>
			<div className="event-timeline__filters">
				<select
					value={filters.domain ?? ""}
					aria-label="按域筛选"
					onChange={(e) =>
						onFilterChange({ ...filters, domain: (e.target.value || undefined) as EventProjection["domain"] | undefined })
					}
				>
					<option value="">全部域</option>
					{DOMAIN_OPTIONS.map((d) => (
						<option key={d} value={d}>
							{eventDomainLabel(d)}
						</option>
					))}
				</select>
				<select
					value={filters.type ?? ""}
					aria-label="按事件类型筛选"
					onChange={(e) => onFilterChange({ ...filters, type: e.target.value || undefined })}
				>
					<option value="">全部类型</option>
					{eventTypes.map((type) => <option key={type} value={type}>{humanizeEventType(type)}</option>)}
				</select>
				{filters.countryId && (
					<button type="button" onClick={() => { onFilterChange({ ...filters, countryId: undefined }); onClearCountry?.() }}>
						清除国家筛选
					</button>
				)}
				{filters.warId && (
					<button type="button" onClick={() => onFilterChange({ ...filters, warId: undefined })}>
						清除战争筛选
					</button>
				)}
			</div>
			<div className="event-timeline__toolbar">
				<span className="event-timeline__result-count" aria-live="polite">{visible.length} 条事件</span>
				<label className="event-timeline__routine-toggle">
					<input type="checkbox" checked={showRoutine} onChange={(e) => setShowRoutine(e.target.checked)} />
					含回合记账项{!showRoutine && routineHidden > 0 && `（已收起 ${routineHidden} 条）`}
				</label>
			</div>
			{visible.length === 0 ? (
				<p className="event-timeline__empty">当前筛选范围内暂无事件{!showAll && <span>（回合 {Math.max(1, currentTurn - 4)}–{currentTurn}）</span>}</p>
			) : (
				<div className="event-timeline__scroll">
					{groups.map((group) => (
						<div className="event-timeline__group" key={group.turn}>
							<h3 className="event-timeline__turn-heading">
								<span>第 {group.turn} 回合</span>
								{group.turn === currentTurn && <em>当前</em>}
								<small>{group.events.length} 条</small>
							</h3>
							<ol className="event-timeline__list">
								{group.events.map((event) => {
									const impactEntries = Object.entries(event.numericImpact)
									const participants = event.actorCountryIds.map((id) => entityName(id, countryNames, "国家"))
									const primaryActor = event.actorCountryIds[0]
									const warId = typeof event.numericImpact.war_id === "string" ? event.numericImpact.war_id : event.subjectIds.find((id) => id.startsWith("war_"))
									const chips = impactChips(event)
									return <li key={event.id} className={`event-timeline__item event-timeline__item--${event.domain.toLowerCase()}${isRoutineEvent(event) ? " event-timeline__item--routine" : ""}`}>
										<span className="event-timeline__icon" aria-hidden="true">{eventIcon(event)}</span>
										<div className="event-timeline__main">
											<div className="event-timeline__headline">
												<strong>{humanizeEventType(event.type)}</strong>
												<span className="event-timeline__domain-tag">{eventDomainLabel(event.domain)}</span>
											</div>
											{participants.length > 0 && <div className="event-timeline__participants">
												{participants.map((name) => <span className="event-timeline__chip event-timeline__chip--party" key={name}>{name}</span>)}
											</div>}
											<p className="event-timeline__description">{event.description}</p>
											{chips.length > 0 && <div className="event-timeline__chips">
												{chips.map((chip) => <span className="event-timeline__chip" key={chip.label}>{chip.label} <b>{chip.text}</b></span>)}
											</div>}
											{(impactEntries.length > 0 || event.sourceCommandId) && <details className="event-timeline__audit">
												<summary>全部数值明细</summary>
												{impactEntries.length > 0 && <dl>{impactEntries.map(([key, value]) => <div key={key}><dt>{fieldLabel(key)}</dt><dd>{impactValueText(key, value, countryNames)}</dd></div>)}</dl>}
												{event.sourceCommandId && <div className="event-timeline__source">来源：本国领导者当回合决策</div>}
											</details>}
											{((primaryActor && onOpenCountry) || (warId && onOpenWar)) && <div className="event-timeline__actions">
												{primaryActor && onOpenCountry && <button type="button" onClick={() => onOpenCountry(primaryActor)}>查看领导者</button>}
												{warId && onOpenWar && <button type="button" onClick={() => onOpenWar(warId)}>打开战争详情</button>}
											</div>}
										</div>
									</li>
								})}
							</ol>
						</div>
					))}
				</div>
			)}
		</section>
	)
}
