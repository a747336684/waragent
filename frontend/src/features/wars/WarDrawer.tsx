/**
 * WarDrawer：参战阵营、战争目标、前线概况、战斗明细（BattleBreakdown）、战争时间线（§3.4/§11.5）。
 *
 * 已知限制（见 STEP_11_REPORT.md 遗留项）：前线以数据列表形式展示部署/补给/战备/士气/掘壕，
 * 未在主地图上叠加图形化前线变化动画（主地图已在步骤 10 高亮前线边界与战斗标记）。
 */
import { useEffect, useState } from "react"
import type { FrontMarker, Viewpoint, WarDetail } from "../../types"
import { getWar } from "../../api/client"
import { BattleBreakdown } from "./BattleBreakdown"
import { useDialogFocusTrap } from "../../hooks/useDialogFocusTrap"

import { battleOutcomeLabel, casusBelliLabel, entityName, warGoalLabel, warStatusLabel } from "../../i18n/labels"

/**
 * 已知限制（见 STEP_11_REPORT.md）：前线部署/补给/掘壕/战备/士气数据仅能通过
 * “本国详情”接口按国家逐个拉取（N+1），且该字典同时含双方键值，在 COUNTRY_VIEW
 * 下整面暂无按阵营裁剪的后端接口。为避免泄露敌方精确兵力，此处仅展示无敏感的结构信息
 * （参战方、边界地区、最近战斗结果），不展示具体兵力数值。
 */


function FrontRow({ front, countryNames: _countryNames, idx }: { front: FrontMarker; countryNames: Record<string, string>; idx: number }): JSX.Element {
	// 注意：边界地区是地区 id，不是国家 id，且本组件没有地区名字典可用，
	// 因此回退时按“地区”拼可读占位，而不是直接显示原始 id 或错标为国家。
	const regionNameFor = (id: string) => entityName(id, undefined, "地区")
	return (
		<li className="war-drawer__front">
			<div className="war-drawer__front-borders">
				前线 #{(idx + 1)}：边界地区 {[...front.borderRegionsA, ...front.borderRegionsB].map(regionNameFor).join("、") || "—"}
			</div>
			{front.lastBattleResult && <div className="war-drawer__front-last-battle">最近战斗结果：{battleOutcomeLabel(front.lastBattleResult)}</div>}
		</li>
	)
}

export type WarDrawerProps = {
	simId: string
	warId: string
	viewpoint: Viewpoint
	viewpointCountryId?: string
	countryNames: Record<string, string>
	fronts: FrontMarker[]
	onClose: () => void
}

export function WarDrawer(props: WarDrawerProps): JSX.Element {
	const { simId, warId, viewpoint, viewpointCountryId, countryNames, fronts, onClose } = props
	const dialogRef = useDialogFocusTrap<HTMLElement>(onClose)
	const [war, setWar] = useState<WarDetail | undefined>(undefined)
	const [error, setError] = useState<string | undefined>(undefined)

	useEffect(() => {
		let cancelled = false
		setWar(undefined)
		setError(undefined)
		getWar(simId, warId, viewpoint, viewpointCountryId)
			.then((w) => {
				if (!cancelled) setWar(w)
			})
			.catch((err) => {
				if (!cancelled) setError(err instanceof Error ? err.message : "加载失败")
			})
		return () => {
			cancelled = true
		}
	}, [simId, warId, viewpoint, viewpointCountryId])

	const nameFor = (id: string) => entityName(id, countryNames, "国家")
	const warFronts = fronts.filter((f) => f.warId === warId)

	return (
		<>
			{/* v1.41：真实遮罩层（以前用 ::before 伪元素，会盖在弹窗上方抢走点击）；点弹窗外即关闭。 */}
			<button type="button" className="drawer-backdrop" aria-label="关闭战争详情" tabIndex={-1} onClick={onClose} />
			<aside ref={dialogRef} tabIndex={-1} className="war-drawer" role="dialog" aria-modal="true" aria-label="战争详情">
			<header className="war-drawer__header">
				<strong>战争详情</strong>
				<button className="drawer-close" type="button" onClick={onClose} aria-label="关闭战争详情" autoFocus>
					✕
				</button>
			</header>
			{error && <p className="war-drawer__error">{error}</p>}
			{!war && !error && <p className="war-drawer__loading">加载中…</p>}
			{war && (
				<div className="war-drawer__body">
					<section className="war-drawer__summary">
						<div>
							<strong>进攻方</strong>：{war.attackers.map(nameFor).join("、")}
						</div>
						<div>
							<strong>防御方</strong>：{war.defenders.map(nameFor).join("、")}
						</div>
						<div>
							<strong>宣战理由</strong>：{casusBelliLabel(war.casusBelli)}
						</div>
						<div>
							<strong>状态</strong>：{warStatusLabel(war.status)}
						</div>
						<div>
							<strong>开始回合</strong>：T{war.startTurn}
							{war.endTurn !== undefined ? `　结束回合：T${war.endTurn}` : ""}
						</div>
						<div className="war-drawer__goals">
							<strong>战争目标</strong>
							<ul>
								{war.warGoals.map((g, i) => (
									<li key={i}>
										{warGoalLabel(g.type)} → {nameFor(g.targetCountryId)}
										{g.targetRegionId ? ` · ${entityName(g.targetRegionId, countryNames, "地区")}` : ""}
										{g.reparationsAmount !== undefined ? `，金额 ${g.reparationsAmount}` : ""}
									</li>
								))}
							</ul>
						</div>
						{Object.keys(war.warScoreByCountry).length > 0 && (
							<div className="war-drawer__scores">
								<strong>战争分数</strong>
								<ul>
									{Object.entries(war.warScoreByCountry).map(([cid, score]) => (
										<li key={cid}>
											{nameFor(cid)}：{score}
										</li>
									))}
								</ul>
							</div>
						)}
						{Object.keys(war.totalCasualtiesByCountry).length > 0 && (
							<div className="war-drawer__casualties">
								<strong>累计伤亡</strong>
								<ul>
									{Object.entries(war.totalCasualtiesByCountry).map(([cid, n]) => (
										<li key={cid}>
											{nameFor(cid)}：{n}
										</li>
									))}
								</ul>
							</div>
						)}
					</section>
					{warFronts.length > 0 && (
						<section className="war-drawer__fronts">
							<strong>前线概况</strong>
							<ul>
								{warFronts.map((f, idx) => (
									<FrontRow key={f.id} front={f} countryNames={countryNames} idx={idx} />
								))}
							</ul>
						</section>
					)}
					<section className="war-drawer__battles">
						<strong>战斗时间线（共 {war.battles.length} 场）</strong>
						{war.battles.length === 0 ? (
							<p>暂无战斗记录</p>
						) : (
							<ol className="war-drawer__battle-list">
								{war.battles
									.slice()
									.sort((a, b) => a.turn - b.turn || (a.sequence ?? 0) - (b.sequence ?? 0))
									.map((b) => (
										<li key={b.id}>
											<BattleBreakdown battle={b} viewpoint={viewpoint} countryNames={countryNames} />
										</li>
									))}
							</ol>
						)}
					</section>
				</div>
			)}
			</aside>
		</>
	)
}
