import { useReducedMotion } from "@/lib/hooks/use-reduced-motion"
import { Logo, StillLogo } from "./Logo"
import { DOTS, DOT_R } from "./logo-shapes"

/** The reply logo while thinking, its dots pulsing in turn clockwise like a typing indicator. */
function ThinkingLogo({
  captioned = true,
}: {
  /** Whether the reduced-motion fallback names the state in words. */
  captioned?: boolean
}) {
  const reducedMotion = useReducedMotion()
  if (reducedMotion) return <StillLogo thinking captioned={captioned} />

  return (
    <span
      data-slot="thinking-logo"
      className="block size-5 shrink-0"
      role="status"
      aria-label="Thinking"
    >
      <Logo className="size-5">
        <g data-slot="thinking-pulse">
          {DOTS.map(({ cx, cy, fill }) => (
            <circle
              key={fill}
              cx={cx}
              cy={cy}
              r={DOT_R}
              fill={fill}
              className="animate-thinking-pulse"
            />
          ))}
        </g>
      </Logo>
    </span>
  )
}

export { ThinkingLogo }
