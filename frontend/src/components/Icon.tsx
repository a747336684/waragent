export type IconName =
	| "emblem"
	| "play"
	| "fastForward"
	| "pause"
	| "settings"
	| "download"
	| "history"
	| "tools"
	| "activity"

export type IconProps = {
	name: IconName
	size?: number
	className?: string
}

/** Small, dependency-free line icons used by the command interface. */
export function Icon({ name, size = 18, className }: IconProps): JSX.Element {
	let content: JSX.Element
	switch (name) {
		case "emblem":
			content = <><path d="M12 2.75 20.2 7.4v9.2L12 21.25 3.8 16.6V7.4L12 2.75Z"/><path d="m8.2 14.9 3.8-6.8 3.8 6.8M9.7 12.2h4.6"/></>
			break
		case "play":
			content = <path d="m8 5 11 7-11 7V5Z"/>
			break
		case "fastForward":
			content = <><path d="m4 6 8 6-8 6V6Z"/><path d="m12 6 8 6-8 6V6Z"/></>
			break
		case "pause":
			content = <><path d="M8 5v14M16 5v14"/></>
			break
		case "settings":
			content = <><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06-2.83 2.83-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21h-4v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06-2.83-2.83.06-.06A1.65 1.65 0 0 0 4.6 15a1.65 1.65 0 0 0-1.51-1H3v-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06L7.04 4.3l.06.06a1.65 1.65 0 0 0 1.82.33h.02a1.65 1.65 0 0 0 .98-1.51V3h4v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06 2.83 2.83-.06.06A1.65 1.65 0 0 0 19.4 9v.02a1.65 1.65 0 0 0 1.51.98H21v4h-.09A1.65 1.65 0 0 0 19.4 15Z"/></>
			break
		case "download":
			content = <><path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/></>
			break
		case "history":
			content = <><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l3 2"/></>
			break
		case "tools":
			content = <><path d="M14.7 6.3a4 4 0 0 0-5 5L3.5 17.5a2.12 2.12 0 0 0 3 3l6.2-6.2a4 4 0 0 0 5-5l-2.4 2.4-3-3 2.4-2.4Z"/></>
			break
		case "activity":
			content = <path d="M3 12h4l2.4-6 5.2 12 2.4-6h4"/>
			break
	}

	return (
		<svg
			className={className}
			width={size}
			height={size}
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			strokeWidth="1.8"
			strokeLinecap="round"
			strokeLinejoin="round"
			aria-hidden="true"
			focusable="false"
		>
			{content}
		</svg>
	)
}
