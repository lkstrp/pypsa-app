import type { ReactNode } from "react"
import { Link } from "react-router"
import { Badge } from "@/components/ui/badge"

const CHIP_CLASS =
  "h-auto overflow-visible px-2 py-0.5 whitespace-normal disabled:pointer-events-none disabled:opacity-60"

/**
 * A settled monitor's outcome as an inline chip, a run
 * reference in the event stream. `to` links out, `onClick` opens something in
 * place, and a chip with neither is a plain span.
 */
export function MonitorChip({
  dot,
  name,
  label,
  duration,
  title,
  to,
  onClick,
  disabled,
}: {
  dot: ReactNode
  name: string
  label: string
  duration?: string | null
  title?: string
  to?: string
  onClick?: () => void
  disabled?: boolean
}) {
  const content = (
    <>
      {dot}
      <span className="font-medium">{name}</span>
      <span className="whitespace-nowrap text-muted-foreground">{label}</span>
      {duration && <span className="whitespace-nowrap text-muted-foreground">{duration}</span>}
    </>
  )

  return to ? (
    <Badge variant="chip" size="lg" render={<Link to={to} />} title={title} className={CHIP_CLASS}>
      {content}
    </Badge>
  ) : onClick ? (
    <Badge
      variant="chip"
      size="lg"
      render={<button type="button" disabled={disabled} onClick={onClick} />}
      title={title}
      className={CHIP_CLASS}
    >
      {content}
    </Badge>
  ) : (
    <Badge variant="chip" size="lg" render={<span />} title={title} className={CHIP_CLASS}>
      {content}
    </Badge>
  )
}
