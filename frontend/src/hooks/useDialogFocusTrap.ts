import { useEffect, useRef } from "react"

const FOCUSABLE = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

/** 将键盘焦点限制在模态抽屉内，并在关闭后还原触发位置。 */
export function useDialogFocusTrap<T extends HTMLElement>(onClose: () => void) {
	const onCloseRef = useRef(onClose)
	onCloseRef.current = onClose
	const returnFocusRef = useRef<HTMLElement | null>(
		typeof document === "undefined" ? null : document.activeElement as HTMLElement | null,
	)
	const dialogRef = useRef<T | null>(null)

	useEffect(() => {
		const dialog = dialogRef.current
		if (!dialog) return
		const focusable = () => Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE))
		if (!dialog.contains(document.activeElement)) (focusable()[0] ?? dialog).focus()
		const onKeyDown = (event: KeyboardEvent) => {
			if (event.key === "Escape") {
				event.preventDefault()
				onCloseRef.current()
				return
			}
			if (event.key !== "Tab") return
			const items = focusable()
			if (items.length === 0) {
				event.preventDefault()
				dialog.focus()
				return
			}
			const first = items[0]!
			const last = items[items.length - 1]!
			if (event.shiftKey && document.activeElement === first) {
				event.preventDefault(); last.focus()
			} else if (!event.shiftKey && document.activeElement === last) {
				event.preventDefault(); first.focus()
			}
		}
		document.addEventListener("keydown", onKeyDown)
		return () => {
			document.removeEventListener("keydown", onKeyDown)
			returnFocusRef.current?.focus()
		}
	}, [])

	return dialogRef
}
