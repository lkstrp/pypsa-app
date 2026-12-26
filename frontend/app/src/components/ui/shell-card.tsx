import type { ComponentProps, ReactNode } from "react"
import { ChevronRight } from "lucide-react"

import { cn } from "@/lib/utils"

/** A card, floating or bare by `surface`, as one element so switching never remounts the content. */
function ShellCard({
  header,
  surface = "card",
  children,
  className,
  ...props
}: { header?: ReactNode; surface?: "card" | "floating" | "ground" } & ComponentProps<"div">) {
  return (
    <div
      data-slot="shell-card"
      data-surface={surface === "ground" ? "ground" : "card"}
      className={cn(
        "flex flex-col overflow-hidden",
        surface !== "ground" && "rounded-(--radius-surface) bg-card text-sm text-card-foreground",
        surface === "card" && "shadow-pane",
        surface === "floating" && "shadow-pop",
        className,
      )}
      {...props}
    >
      {header}
      {children}
    </div>
  )
}

/** The single header row: tabs, a path or a title on the left, actions on the right. */
function ShellCardHeader({
  children,
  actions,
  className,
  ...props
}: { actions?: ReactNode } & ComponentProps<"div">) {
  return (
    <div
      data-slot="shell-card-header"
      className={cn("flex h-10.5 shrink-0 items-center gap-1 px-1.5 print:hidden", className)}
      {...props}
    >
      {children}
      {actions}
    </div>
  )
}

function ShellCardPath({ segments }: { segments: ReactNode[] }) {
  return (
    <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1 px-2 text-sm">
      {segments.map((segment, i) => {
        const last = i === segments.length - 1
        return (
          <span key={i} className="flex min-w-0 items-center gap-1">
            {i > 0 && <ChevronRight className="size-3.5 shrink-0 text-muted-foreground" />}
            {last ? (
              <h1 className="truncate font-medium text-foreground">{segment}</h1>
            ) : (
              <span className="truncate text-muted-foreground">{segment}</span>
            )}
          </span>
        )
      })}
    </nav>
  )
}

function ShellCardTitle({ children }: { children: ReactNode }) {
  return <h1 className="truncate px-2 text-sm font-medium">{children}</h1>
}

function ShellCardBody({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("min-h-0 flex-1", className)}>{children}</div>
}

export { ShellCard, ShellCardHeader, ShellCardPath, ShellCardTitle, ShellCardBody }
