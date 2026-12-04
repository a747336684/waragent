/**
 * 双滑块区间选择条：一个参数一条拖动条，左右两个滑块分别控制区间下限/上限。
 * 纯原生实现（两个重叠的 <input type="range"> + 一条填充段），不引入额外依赖。
 *
 * 已知取舍：当两个滑块完全重合时，渲染在后的「上限」滑块位于上层，先向右拖开
 * 上限后即可分别拖动两个滑块。
 */
type Props = {
	/** 整条轨道允许的最小值 */
	min: number
	/** 整条轨道允许的最大值 */
	max: number
	/** 步长 */
	step: number
	/** 当前区间下限 */
	valueMin: number
	/** 当前区间上限 */
	valueMax: number
	/** 区间变化回调（保证 lo <= hi） */
	onChange: (lo: number, hi: number) => void
	/** 无障碍标签前缀，如「国家数」 */
	label: string
}

export function DualRangeSlider({ min, max, step, valueMin, valueMax, onChange, label }: Props) {
	const lo = Math.min(valueMin, valueMax)
	const hi = Math.max(valueMin, valueMax)
	const span = max - min || 1
	const loPct = ((lo - min) / span) * 100
	const hiPct = ((hi - min) / span) * 100
	return (
		<div className="dual-range">
			<div className="dual-range__rail" />
			<div className="dual-range__fill" style={{ left: `${loPct}%`, width: `${Math.max(0, hiPct - loPct)}%` }} />
			<input
				type="range"
				aria-label={`${label}下限`}
				min={min}
				max={max}
				step={step}
				value={lo}
				onChange={(e) => {
					const v = Number(e.target.value)
					onChange(Math.min(v, hi), hi)
				}}
			/>
			<input
				type="range"
				aria-label={`${label}上限`}
				min={min}
				max={max}
				step={step}
				value={hi}
				onChange={(e) => {
					const v = Number(e.target.value)
					onChange(lo, Math.max(v, lo))
				}}
			/>
		</div>
	)
}
