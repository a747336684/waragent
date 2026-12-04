/**
 * BattleBreakdown：投入、全部倍率、有效战力、随机值与种子、阈值判定、伤亡与控制权变化（§3.4/§11.28）。
 *
 * 硬约束（§11.28/§11.25）：COUNTRY_VIEW 下敌方倍率字段由后端 project_battle 整项省略（非置空），
 * 本组件只渲染 battle.inputs 中实际存在的键，不补全、不猜测、不置空展示。
 */
import type { BattleDetail, BattleDetailExtras, Viewpoint } from "../../types"
import { actionIconForRaw } from "../../api/normalize"
import { battleOutcomeLabel, entityName, fieldLabel, militaryActionLabel } from "../../i18n/labels"

function formatValue(v: unknown): string {
	if (typeof v === "number") return Number.isInteger(v) ? String(v) : v.toFixed(3)
	if (typeof v === "string") return v
	if (Array.isArray(v)) {
		return v.map((item) => (item && typeof item === "object" ? JSON.stringify(item) : String(item))).join("；")
	}
	if (v && typeof v === "object") return JSON.stringify(v)
	return ""
}

export type BattleBreakdownProps = {
	battle: BattleDetail & BattleDetailExtras
	viewpoint: Viewpoint
	/** 国家 id -> 国名；缺失时由 entityName() 拼出可读占位，不展示原始 id。 */
	countryNames?: Record<string, string>
}

export function BattleBreakdown(props: BattleBreakdownProps): JSX.Element {
	const { battle, viewpoint, countryNames } = props
	const nameFor = (id: string) => entityName(id, countryNames, "国家")
	const inputEntries = Object.entries((battle.inputs ?? {}) as Record<string, unknown>)

	return (
		<section className="battle-breakdown" aria-label="战斗详情">
			<header className="battle-breakdown__header">
				<span className="battle-breakdown__action">
					{actionIconForRaw(String(battle.action)) ?? "•"} {militaryActionLabel(String(battle.action))}
				</span>
				<span className={`battle-breakdown__outcome battle-breakdown__outcome--${(battle.outcome ?? "").toLowerCase()}`}>
					{battleOutcomeLabel(battle.outcome)}
				</span>
				{battle.controlChanged && <span className="battle-breakdown__control-changed">控制权已变化</span>}
			</header>
			<dl className="battle-breakdown__facts">
				<div>
					<dt>回合</dt>
					<dd>T{battle.turn}</dd>
				</div>
				<div>
					<dt>目标地区</dt>
					<dd>{entityName(battle.targetRegionId, undefined, "地区")}</dd>
				</div>
				<div>
					<dt>进攻方</dt>
					<dd>{battle.attackerCountries.map(nameFor).join("、")}</dd>
				</div>
				<div>
					<dt>防御方</dt>
					<dd>{battle.defenderCountries.map(nameFor).join("、")}</dd>
				</div>
				{battle.commitment !== undefined && (
					<div>
						<dt>投入烈度</dt>
						<dd>{formatValue(battle.commitment)}</dd>
					</div>
				)}
				{battle.combatScore !== undefined && (
					<div>
						<dt>战斗得分</dt>
						<dd>{formatValue(battle.combatScore)}</dd>
					</div>
				)}
				{battle.powerRatio !== undefined && (
					<div>
						<dt>战力比</dt>
						<dd>{formatValue(battle.powerRatio)}</dd>
					</div>
				)}
				{battle.surpriseBonus !== undefined && (
					<div>
						<dt>突袭加成（结果）</dt>
						<dd>{formatValue(battle.surpriseBonus)}</dd>
					</div>
				)}
				{battle.seededRandom !== undefined && (
					<div>
						<dt>随机扰动值</dt>
						<dd>{formatValue(battle.seededRandom)}</dd>
					</div>
				)}
				{battle.rngSeed !== undefined && (
					<div>
						<dt>随机种子</dt>
						<dd>{battle.rngSeed}</dd>
					</div>
				)}
				{battle.attackerLosses !== undefined && (
					<div>
						<dt>进攻方伤亡</dt>
						<dd>{battle.attackerLosses}</dd>
					</div>
				)}
				{battle.defenderLosses !== undefined && (
					<div>
						<dt>防御方伤亡</dt>
						<dd>{battle.defenderLosses}</dd>
					</div>
				)}
			</dl>
			<section className="battle-breakdown__inputs" aria-label="倍率与投入明细">
				<h4>倍率与投入明细</h4>
				{inputEntries.length === 0 ? (
					<p className="battle-breakdown__inputs-empty">本视角无可展示的倍率明细</p>
				) : (
					<dl>
						{inputEntries.map(([key, value]) => (
							<div key={key}>
								<dt>{fieldLabel(key)}</dt>
								<dd>{formatValue(value)}</dd>
							</div>
						))}
					</dl>
				)}
				{viewpoint === "COUNTRY_VIEW" && (
					<p className="battle-breakdown__viewpoint-note">国家视角：敌方倍率字段不展示（非置空，整项隐藏）</p>
				)}
			</section>
		</section>
	)
}
