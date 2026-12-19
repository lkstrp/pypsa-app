import type { ReactNode } from "react"
import { Card } from "@/components/ui/card"
import { cn } from "@/lib/utils"

type GlobalPageWidth = "projects" | "admin" | "center"

/** Content cap and top padding per page kind; `center` has neither and centres both ways. */
const WIDTH: Record<GlobalPageWidth, string> = {
  projects: "max-w-[920px] pt-7",
  admin: "max-w-[1152px] pt-2.5",
  center: "justify-center pt-4.5",
}

/** A global page: one surface card filling the stage, with `header` as its top row above the scrolling content. */
export function GlobalPage({
  width,
  header,
  children,
}: {
  width: GlobalPageWidth
  header?: ReactNode
  children: ReactNode
}) {
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col px-(--stage-gap) pb-(--stage-gap)">
      <Card variant="surface" className="min-h-0 flex-1 gap-0 py-0">
        {header}
        <div className="min-h-0 flex-1 overflow-y-auto" data-slot="global-page-body">
          <div
            className={cn("mx-auto flex min-h-full w-full flex-col px-5.5 pb-4.5", WIDTH[width])}
          >
            {children}
          </div>
        </div>
      </Card>
    </div>
  )
}

/** Title, description and actions of a global page. */
export function GlobalPageHeader({
  title,
  description,
  actions,
}: {
  title: ReactNode
  description?: ReactNode
  actions?: ReactNode
}) {
  return (
    <div className="mb-4 flex flex-wrap items-end gap-4">
      <div className="min-w-48 flex-1">
        <h1 className="text-title">{title}</h1>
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
