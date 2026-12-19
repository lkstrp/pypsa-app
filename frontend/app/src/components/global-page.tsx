import type { ReactNode } from "react"
import { ShellCard } from "@/components/ui/shell-card"
import { cn } from "@/lib/utils"

type GlobalPageWidth = "projects" | "admin" | "center"

/** Content cap and top padding per page kind; `center` has neither and centres both ways. */
const WIDTH: Record<GlobalPageWidth, string> = {
  projects: "max-w-[920px] pt-7",
  admin: "max-w-[1152px] pt-2.5",
  center: "justify-center pt-4.5",
}

/** A global page: one ShellCard filling the stage, with `header` (a ShellCardHeader) as its top row above the scrolling content. */
export function GlobalPage({
  width,
  header,
  aside,
  children,
}: {
  width: GlobalPageWidth
  header: ReactNode
  /** A fixed left column beside the scrolling content, such as a section nav. */
  aside?: ReactNode
  children: ReactNode
}) {
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col px-(--stage-gap) pb-(--stage-gap)">
      <ShellCard header={header} className="min-h-0 flex-1">
        <div className="flex min-h-0 flex-1 max-md:flex-col">
          {aside}
          <div className="min-h-0 min-w-0 flex-1 overflow-y-auto" data-slot="global-page-body">
            <div
              className={cn("mx-auto flex min-h-full w-full flex-col px-5.5 pb-4.5", WIDTH[width])}
            >
              {children}
            </div>
          </div>
        </div>
      </ShellCard>
    </div>
  )
}

/** Title, description and actions of a global page. */
export function GlobalPageHeader({
  title,
  description,
  actions,
}: {
  /** Omitted where the card header already carries the page title. */
  title?: ReactNode
  description?: ReactNode
  actions?: ReactNode
}) {
  return (
    <div className="mb-4 flex flex-wrap items-end gap-4">
      <div className="min-w-48 flex-1">
        {title && <h2 className="text-title">{title}</h2>}
        {description && <p className="mt-0.75 text-sm text-muted-foreground">{description}</p>}
      </div>
      {actions && (
        <div className="flex flex-wrap items-center justify-start gap-2 md:justify-end">
          {actions}
        </div>
      )}
    </div>
  )
}
