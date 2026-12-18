import * as React from "react"

import { cn } from "@/lib/utils"

type BarStatus = "COMPLETED" | "FAILED" | "RUNNING" | "QUEUED"

const BAR_FILL: Record<BarStatus, string> = {
  COMPLETED: "bg-primary",
  FAILED: "bg-destructive",
  RUNNING: "bg-info animate-pulse",
  // Never drawn: a QUEUED job has no started_at, so it has no geometry.
  QUEUED: "bg-muted",
}

// A cached bar keeps its status colour as an outline, with no fill.
const BAR_OUTLINE: Record<BarStatus, string> = {
  COMPLETED: "border border-primary bg-transparent",
  FAILED: "border border-destructive bg-transparent",
  RUNNING: "border border-info bg-transparent",
  QUEUED: "border border-muted-foreground bg-transparent",
}

/** A name column row: hover tint, and the pressed tint with medium weight. */
function TimelineLabel({ className, ...props }: React.ComponentProps<"button">) {
  return (
    <button
      data-slot="timeline-label"
      type="button"
      className={cn("hover:bg-muted aria-pressed:bg-muted aria-pressed:font-medium", className)}
      {...props}
    />
  )
}

/** A job bar in its status fill, outlined when cached, ringed when selected. */
function TimelineBar({
  status,
  cached,
  selected,
  className,
  ...props
}: React.ComponentProps<"button"> & { status: BarStatus; cached?: boolean; selected?: boolean }) {
  return (
    <button
      data-slot="timeline-bar"
      type="button"
      className={cn(
        "rounded-xs",
        BAR_FILL[status],
        cached && BAR_OUTLINE[status],
        selected && "ring-2 ring-foreground ring-inset",
        className,
      )}
      {...props}
    />
  )
}

/** The axis header that stays at the top of the scroll box over the rows. */
function TimelineHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="timeline-header"
      className={cn("sticky top-0 z-raised bg-background", className)}
      {...props}
    />
  )
}

/** The panel that opens under a row, over the rows below it. */
function TimelinePeek({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="timeline-peek"
      className={cn("absolute inset-x-0 z-raised bg-background", className)}
      {...props}
    />
  )
}

/** The time track, with a hairline on its left edge. */
function TimelineTrack({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div data-slot="timeline-track" className={cn("relative border-l", className)} {...props} />
  )
}

/** A vertical line placed by `left`: an axis `tick`, or the dashed `failure` marker. */
function TimelineLine({
  variant = "tick",
  className,
  ...props
}: React.ComponentProps<"div"> & { variant?: "tick" | "failure" }) {
  return (
    <div
      data-slot="timeline-line"
      className={cn(
        "absolute inset-y-0 border-l",
        variant === "tick" ? "border-border/50" : "border-dashed border-destructive",
        className,
      )}
      {...props}
    />
  )
}

export { TimelineBar, TimelineHeader, TimelineLabel, TimelineLine, TimelinePeek, TimelineTrack }
