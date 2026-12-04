/**
 * TurnController：▶下一回合（手动单步）、⏩自动推演/⏸暂停（连续推进开关）（§3.4 / §11.28 props 契约）。
 *
 * 硬约束：结算期间禁用“下一回合”并显示阶段进度；重复点击不得重复请求（携带 idempotency_key，
 * 由调用方在 onAdvance 内部保证，本组件只负责 busy 时禁用按钮）。
 * 自动推演进行中时：禁用手动单步，但“暂停”按钮始终可点，使用户能随时停止连续推进。
 */
import type { SimulationStatus, TurnPhase } from "../types"
import { TURN_PHASES } from "../types"
import { turnPhaseLabel } from "../i18n/labels"
import { Icon } from "./Icon"

export type TurnControllerProps = {
	turn: number
	maxTurns: number
	status: SimulationStatus
	currentPhase?: TurnPhase
	busy: boolean
	autoRun: boolean
	onAdvance: () => void
	onToggleAutoRun: () => void
}

export function TurnController(props: TurnControllerProps): JSX.Element {
	const { turn, maxTurns, status, currentPhase, busy, autoRun, onAdvance, onToggleAutoRun } = props
	const phaseIndex = currentPhase ? TURN_PHASES.indexOf(currentPhase) : -1
	const isTerminal = status === "COMPLETED" || status === "FAILED"
	const atMax = turn >= maxTurns
	// 手动单步：忙碌 / 自动推演进行中 / 终局 / 到达最大回合时禁用。
	const canAdvance = !busy && !autoRun && !isTerminal && !atMax
	// 开启自动推演：与单步相同的可用条件；开启后“暂停”按钮不受 busy 影响，始终可点。
	const canStartAuto = !busy && !isTerminal && !atMax
	const advanceLabel = status === "CREATED" ? "开始并推进" : status === "PAUSED" ? "继续并推进" : "下一回合"
	const turnProgress = Math.min(100, Math.max(0, (turn / Math.max(1, maxTurns)) * 100))

	return (
		<div className="turn-controller" aria-label="回合控制">
			<div className="turn-controller__state">
				<span>推演控制</span>
				<strong>{autoRun ? "自动推演中" : busy ? "正在结算" : "等待命令"}</strong>
				<div className="turn-controller__turn-rail" aria-hidden="true"><span style={{ width: `${turnProgress}%` }} /></div>
			</div>
			<div className="turn-controller__actions">
				<button className="button button--primary" type="button" disabled={!canAdvance} onClick={onAdvance}>
					<Icon name="play" size={16} /> {busy && !autoRun ? "结算中…" : advanceLabel}
				</button>
				{autoRun ? (
					<button className="button button--secondary" type="button" onClick={onToggleAutoRun}>
						<Icon name="pause" size={16} /> 暂停
					</button>
				) : (
					<button className="button button--secondary" type="button" disabled={!canStartAuto} onClick={onToggleAutoRun}>
						<Icon name="fastForward" size={16} /> 自动推演
					</button>
				)}
			</div>
			{busy && currentPhase && (
				<div className="turn-controller__phase-progress" role="status">
					<span>
						阶段 {phaseIndex + 1}/{TURN_PHASES.length}：{turnPhaseLabel(currentPhase)}
					</span>
					<progress value={phaseIndex + 1} max={TURN_PHASES.length} aria-label={`回合阶段进度：${phaseIndex + 1}/${TURN_PHASES.length}`} />
				</div>
			)}
		</div>
	)
}
