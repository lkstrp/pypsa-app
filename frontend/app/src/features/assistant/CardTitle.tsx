/** A chat card's title row, with `Kept` at its end and the card's actions shown over it. */
import type { ReactNode } from "react"

/** Lies on the title line over `Kept`, small enough not to reach the content below; in flow and
 *  full size on a coarse pointer, which always shows it. */
export const CARD_ACTIONS_CLASSES =
  "absolute top-1/2 right-0 z-overlay -translate-y-1/2 pointer-fine:p-0 pointer-fine:[&_button]:size-6 pointer-coarse:static pointer-coarse:ml-auto pointer-coarse:translate-y-0"

export function CardTitle({
  title,
  kept,
  children,
}: {
  title: string | null | undefined
  kept: boolean | undefined
  /** The actions, carrying `CARD_ACTIONS_CLASSES`. */
  children: ReactNode
}) {
  return (
    <div className="relative mb-1 flex flex-wrap items-center gap-2 text-sm">
      <span className="min-w-0 flex-1 truncate font-medium text-foreground" title={title ?? ""}>
        {title}
      </span>
      {kept && <span className="text-xs text-muted-foreground">Kept</span>}
      {children}
    </div>
  )
}
