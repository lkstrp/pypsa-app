import { ChevronDown } from "lucide-react"
import type { ComponentProps, ReactNode } from "react"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { cn } from "@/lib/utils"

const RAIL = {
  solid: "ml-1.5 border-l border-ring pl-4",
  // A side branch.
  dashed: "my-0.5 ml-px border-l border-dashed border-ring pl-3",
}

/** A vertical line with rows on it. */
function Rail({
  variant = "solid",
  className,
  ...props
}: ComponentProps<"div"> & { variant?: keyof typeof RAIL }) {
  return (
    <div
      data-slot="rail"
      data-variant={variant}
      className={cn("flex min-w-0 flex-col gap-px", RAIL[variant], className)}
      {...props}
    />
  )
}

/** A dot on a solid rail and what it stands for, hollow while the step waits to start. */
function RailStep({
  state = "started",
  trailing,
  className,
  children,
  ...props
}: ComponentProps<"div"> & { state?: "started" | "waiting"; trailing?: ReactNode }) {
  return (
    <div
      data-slot="rail-step"
      data-state={state}
      className={cn(
        // Even padding, so the dot at half height sits level with the text.
        "relative flex items-center gap-1.5 py-px text-xs not-first:mt-2",
        // Hides the rail above a first dot and below a last one, so the line ends on the dots.
        "before:absolute before:-left-[17px] before:w-px before:bg-ground in-data-[surface=card]:before:bg-card",
        "first:before:top-0 first:before:bottom-1/2 last:before:top-1/2 last:before:bottom-0",
        "only:before:top-0",
        state === "started" ? "font-semibold" : "font-medium text-muted-foreground",
        className,
      )}
      {...props}
    >
      <span
        aria-hidden
        className={cn(
          "absolute top-1/2 rounded-full ring-3 ring-ground in-data-[surface=card]:ring-card",
          state === "started"
            ? "-left-[20.5px] size-2 -translate-y-1/2 bg-foreground"
            : "-left-5 size-[7px] -translate-y-1/2 border-[1.5px] border-muted-foreground bg-ground in-data-[surface=card]:bg-card",
        )}
      />
      <span className="min-w-0 truncate">{children}</span>
      {trailing && (
        <span className="shrink-0 font-normal text-muted-foreground tabular-nums">{trailing}</span>
      )}
    </div>
  )
}

/** One row of icon, verb, object and trailing value, unfolding to `children`. */
function RailRow({
  rowId,
  icon,
  verb,
  object,
  trailing,
  wraps = false,
  children,
}: {
  /** Names the row as a scroll target. */
  rowId?: string
  icon: ReactNode
  verb?: ReactNode
  object?: ReactNode
  trailing?: ReactNode
  /** The object may take more than one line, so the icons hold to the first. */
  wraps?: boolean
  children?: ReactNode
}) {
  const row = (
    <>
      <span className={cn("flex shrink-0 [&_svg]:size-3.5", wraps && "mt-px")}>{icon}</span>
      {verb && (
        <span className="max-w-full shrink-0 truncate font-medium text-foreground">{verb}</span>
      )}
      {object && <span className="min-w-0 truncate">{object}</span>}
      {trailing && <span className="ml-auto shrink-0 pl-1.5 tabular-nums">{trailing}</span>}
    </>
  )
  const line = cn(
    "flex w-full min-w-0 gap-1.5 py-0.5 text-xs text-muted-foreground",
    wraps ? "items-start" : "items-center",
  )

  if (!children) {
    return (
      <div data-slot="rail-row" data-row-id={rowId} className={line}>
        {row}
      </div>
    )
  }
  return (
    <Collapsible data-slot="rail-row" data-row-id={rowId} className="w-full min-w-0">
      <CollapsibleTrigger
        className={cn(
          line,
          "group/rail-row text-left outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset",
        )}
      >
        {row}
        <ChevronDown
          className={cn(
            "size-3.5 shrink-0 opacity-0 transition group-hover/rail-row:opacity-100 group-focus-visible/rail-row:opacity-100 group-data-[panel-open]/rail-row:rotate-180 group-data-[panel-open]/rail-row:opacity-100",
            !trailing && "ml-auto",
            wraps && "mt-px",
          )}
        />
      </CollapsibleTrigger>
      <CollapsibleContent className="flex flex-col gap-2 pt-1 pb-2 pl-5">
        {children}
      </CollapsibleContent>
    </Collapsible>
  )
}

export { Rail, RailStep, RailRow }
