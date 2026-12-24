import { ArrowRight, ChevronRight, GitBranch, ListTree, Loader2 } from "lucide-react"
import { useEffect, useRef, useState, type ReactNode } from "react"
import { RunStatusBadge } from "@/components/run-status"
import { Badge } from "@/components/ui/badge"
import type { BadgeVariant } from "@/components/ui/badge-variants"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Rail, RailRow, RailStep } from "@/components/ui/rail"
import { useSessionStudy } from "@/lib/api/queries"
import type { BranchReportPart, MonitorResponse } from "@/lib/api/types"
import { formatDuration } from "@/lib/format"
import { useTick } from "@/lib/use-tick"
import { BranchReport } from "./BranchReport"
import { isLiveWatch, useWatch, type Watch } from "./live-work"
import {
  timelineOf,
  toolCount,
  type BranchState,
  type TimelineCall,
  type TimelineRow,
} from "./timeline"
import { toolWords } from "./tool-words"
import type { TurnView } from "./turn"

/** A settled reply's duration, none if interrupted since that ends when the server noticed. */
function durationOf({ status, createdAt, completedAt }: TurnView): string | null {
  if (status === "streaming" || status === "interrupted") return null
  return createdAt && completedAt ? formatDuration(createdAt, completedAt) : null
}

function foldedLine(duration: string | null, tools: number): string {
  const worked = duration ? `Worked ${duration}` : "Worked"
  if (tools === 0) return worked
  return `${worked} · ${tools} ${tools === 1 ? "tool" : "tools"}`
}

/** A request to show one row, counted by `n` so asking again works. */
export interface Reveal {
  rowId: string
  n: number
}

/** One reply's work, open while the turn streams and folded to one line once it settles. */
export function WorkTimeline({
  view,
  watches,
  lastReply,
  reveal,
}: {
  view: TurnView
  watches?: Watch[]
  lastReply?: boolean
  reveal?: Reveal
}) {
  const rows = timelineOf(view, { watches, lastReply })
  const streaming = view.status === "streaming"
  // A click holds only for the phase it was made in, so settling folds the timeline.
  const [choice, setChoice] = useState<{ streaming: boolean; open: boolean } | null>(null)
  const open = choice?.streaming === streaming ? choice.open : streaming
  const duration = durationOf(view)

  const [revealed, setRevealed] = useState<number>()
  if (reveal && reveal.n !== revealed) {
    setRevealed(reveal.n)
    setChoice({ streaming, open: true })
  }
  const root = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!reveal) return
    const rowsById = Array.from(root.current?.querySelectorAll("[data-row-id]") ?? [])
    const row = rowsById.find((el) => el.getAttribute("data-row-id") === reveal.rowId)
    row?.scrollIntoView({ block: "center" })
  }, [reveal])

  return (
    <Collapsible
      ref={root}
      open={open}
      onOpenChange={(open) => setChoice({ streaming, open })}
      className="w-full min-w-0"
    >
      <CollapsibleTrigger className="group/timeline flex items-center gap-1.5 py-0.5 text-xs text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset">
        {streaming ? (
          <Loader2 className="size-3.5 shrink-0 animate-spin" aria-hidden />
        ) : (
          <ListTree className="size-3.5 shrink-0" aria-hidden />
        )}
        <span>{streaming ? "Working" : foldedLine(duration, toolCount(rows))}</span>
        <ChevronRight className="size-3.5 shrink-0 transition-transform group-data-[panel-open]/timeline:rotate-90" />
      </CollapsibleTrigger>
      <CollapsibleContent className="pt-1">
        <Rail>{renderRows(rows, duration, view.sessionId)}</Rail>
      </CollapsibleContent>
    </Collapsible>
  )
}

function renderRows(rows: TimelineRow[], duration: string | null, sessionId: string): ReactNode {
  return rows.map((row) => {
    switch (row.kind) {
      case "step":
        return (
          <RailStep key={row.id} trailing={duration}>
            {row.title}
          </RailStep>
        )
      case "tool":
        return <ToolRow key={row.id} call={row.call} />
      case "handover":
        return (
          <RailRow
            key={row.id}
            icon={<ArrowRight />}
            verb={row.title ? `Moved on to ${row.title}` : "Left the study"}
          />
        )
      case "branch":
        return (
          <Rail key={row.id} variant="dashed">
            <RailRow
              rowId={row.id}
              icon={<GitBranch />}
              verb={row.title}
              trailing={
                <span className="flex items-center gap-1.5">
                  {row.report?.node.id === "bundle_review" && STORED.has(row.state) && (
                    <StaleMark sessionId={sessionId} report={row.report} />
                  )}
                  <BranchStateMark state={row.state} />
                </span>
              }
            >
              {/* Without a report, the call's own answer says why it failed. */}
              {!row.report && row.call.summary ? <CallDetail call={row.call} /> : null}
            </RailRow>
            {renderRows(row.rows, duration, sessionId)}
            {row.report && <BranchReport report={row.report} />}
          </Rail>
        )
      case "watch":
        return <WatchRow key={row.id} monitor={row.monitor} />
      case "waiting":
        return (
          <RailStep key="waiting" state="waiting" trailing="waits for the run">
            {row.title}
          </RailStep>
        )
    }
  })
}

/** A watched run, spinning while live and frozen on how it ended. */
function WatchRow({ monitor }: { monitor: MonitorResponse }) {
  const live = isLiveWatch(monitor)
  useTick(live)
  const { status, cancelling, jobs, clock } = useWatch(monitor)
  const { icon: Icon } = toolWords("monitor")
  return (
    <RailRow
      rowId={monitor.id}
      icon={live ? <Loader2 className="animate-spin" role="img" aria-label="Running" /> : <Icon />}
      verb="Watching"
      object={monitor.name}
      trailing={
        <span className="flex items-center gap-1.5">
          {!live && <SettledBadge monitor={monitor} status={status} cancelling={cancelling} />}
          {/* The thread is a live region, which would read out every tick. */}
          <span aria-live="off">{jobs ? `${jobs} · ${clock}` : clock}</span>
        </span>
      }
    />
  )
}

function SettledBadge({
  monitor,
  status,
  cancelling,
}: {
  monitor: MonitorResponse
  status: ReturnType<typeof useWatch>["status"]
  cancelling: boolean
}) {
  if (monitor.state === "expired") {
    return (
      <Badge size="sm" variant="warning">
        Timed out
      </Badge>
    )
  }
  if (status) return <RunStatusBadge size="sm" status={status} cancelling={cancelling} />
  return (
    <Badge size="sm" variant="muted">
      Done
    </Badge>
  )
}

const BRANCH_BADGE: Record<
  Exclude<BranchState, "running">,
  { label: string; variant: BadgeVariant }
> = {
  stopped: { label: "Stopped", variant: "muted" },
  done: { label: "Done", variant: "muted" },
  passed: { label: "Dry run passed", variant: "success" },
  "dry-run-failed": { label: "Dry run failed", variant: "destructive" },
  "cut-short": { label: "Cut short", variant: "warning" },
  declined: { label: "No result", variant: "muted" },
  failed: { label: "Failed", variant: "destructive" },
}

function BranchStateMark({ state }: { state: BranchState }) {
  if (state === "running") {
    return <Loader2 className="size-3.5 animate-spin" role="img" aria-label="Running" />
  }
  const { label, variant } = BRANCH_BADGE[state]
  return (
    <Badge size="sm" variant={variant}>
      {label}
    </Badge>
  )
}

/** The states of a bundle review the study stores, `done` when it names no dry run. */
const STORED = new Set<BranchState>(["done", "passed", "dry-run-failed"])

/** Marks the study's stored review once the bundle has changed since it. */
function StaleMark({ sessionId, report }: { sessionId: string; report: BranchReportPart }) {
  const study = useSessionStudy(sessionId).data?.study
  if (!study?.review || study.review_current) return null
  // The part names no review, so its summary tells the stored one.
  if (study.review.plain_summary !== report.summary) return null
  return (
    <Badge size="sm" variant="warning">
      Stale
    </Badge>
  )
}

/** One tool call. */
function ToolRow({ call }: { call: TimelineCall }) {
  const { verb, icon: Icon } = toolWords(call.name)
  return (
    <RailRow
      icon={
        <span
          data-state={call.state}
          className="flex data-[state=incomplete]:opacity-40"
          aria-hidden
        >
          {call.state === "running" ? <Loader2 className="animate-spin" /> : <Icon />}
        </span>
      }
      verb={verb}
      object={argsSnippet(call.args)}
    >
      <CallDetail call={call} />
    </RailRow>
  )
}

function CallDetail({ call }: { call: TimelineCall }) {
  return (
    <>
      <Section label="Arguments">
        <pre className="overflow-x-auto font-mono text-2xs leading-relaxed text-muted-foreground">
          {formatJson(call.args)}
        </pre>
      </Section>
      {call.summary && (
        <Section label="Result">
          <p className="text-xs whitespace-pre-wrap text-muted-foreground">{call.summary}</p>
        </Section>
      )}
    </>
  )
}

function Section({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className="text-xs font-medium text-muted-foreground">{label}</span>
      {children}
    </div>
  )
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

/** The first line of the first string argument a reader can tell apart. */
function argsSnippet(args: unknown): string {
  if (!args || typeof args !== "object") return ""

  for (const value of Object.values(args as Record<string, unknown>)) {
    if (typeof value !== "string") continue
    const [line] = value.trim().split("\n", 1)
    if (line && !UUID.test(line)) return line
  }
  return ""
}

/** Pretty-print anything, including the values JSON refuses to serialize. */
function formatJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2) ?? String(value)
  } catch {
    return String(value)
  }
}
