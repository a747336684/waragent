/**
 * AgentCallStatus 徽章。文字 + 颜色双重表示，不仅靠颜色。
 */
import type { AgentCallStatus } from "../types"
import { AGENT_CALL_STATUS_LABEL } from "../i18n/labels"

// 文案统一由 i18n/labels.ts 提供，避免同一枚举在多处各自翻译。
const STATUS_LABEL = AGENT_CALL_STATUS_LABEL as Record<AgentCallStatus, string>

export function AgentCallStatusBadge({ status }: { status: AgentCallStatus }): JSX.Element {
	return (
		<span
			className={`agent-status-badge agent-status-badge--${status.toLowerCase()}`}
			title={`AI 决策状态：${STATUS_LABEL[status]}`}
		>
			<span className="agent-status-badge__dot" aria-hidden="true" />
			{STATUS_LABEL[status]}
		</span>
	)
}
