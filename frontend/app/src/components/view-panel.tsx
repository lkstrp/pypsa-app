import { useId, type ReactNode } from "react"
import { X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { ShellCardHeader } from "@/components/ui/shell-card"

/** The frame of a rail view: its title, its actions and Close above a scrolling list. */
export function ViewPanel({
  title,
  actions,
  toolbar,
  onClose,
  children,
}: {
  title: string
  actions?: ReactNode
  /** Stays put between the header and the scrolling list. */
  toolbar?: ReactNode
  onClose: () => void
  children: ReactNode
}) {
  const titleId = useId()
  return (
    <section aria-labelledby={titleId} className="flex min-h-0 flex-1 flex-col">
      <ShellCardHeader className="pr-2 pl-4 max-md:min-h-11 max-md:[&_button]:size-11">
        <h2 id={titleId} className="min-w-0 flex-1 truncate text-panel font-semibold">
          {title}
        </h2>
        {actions}
        <IconButton label="Close" variant="muted" onClick={onClose}>
          <X />
        </IconButton>
      </ShellCardHeader>
      {toolbar}
      <div className="min-h-0 flex-1 overflow-y-auto p-2">{children}</div>
    </section>
  )
}
