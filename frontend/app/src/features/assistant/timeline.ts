import type { BranchReportPart, MonitorResponse, ToolCallPart } from "@/lib/api/types"
import { isLiveWatch, type Watch } from "./live-work"
import type { TurnView } from "./turn"

export interface TimelineCall {
  name: string
  args: unknown
  summary: string
  state: "running" | "done" | "incomplete"
}

export type BranchState =
  | "running"
  | "stopped"
  | "done"
  | "passed"
  | "dry-run-failed"
  | "cut-short"
  | "declined"
  | "failed"

interface BranchRow {
  kind: "branch"
  /** The spawn call's id. */
  id: string
  title: string
  state: BranchState
  call: TimelineCall
  rows: TimelineRow[]
  report: BranchReportPart | null
}

export type TimelineRow =
  | { kind: "step"; id: string; title: string }
  | { kind: "tool"; id: string; call: TimelineCall }
  | { kind: "handover"; id: string; title: string | null }
  | BranchRow
  | { kind: "watch"; id: string; monitor: MonitorResponse }
  /** The study step that starts once the watched run settles. */
  | { kind: "waiting"; title: string }

/** An empty summary means running while streaming, incomplete only if the turn stopped or failed. */
function callOf(part: ToolCallPart, status: TurnView["status"]): TimelineCall {
  const summary = part.summary
  let state: TimelineCall["state"] = "done"
  if (!summary && status === "streaming") state = "running"
  else if (!summary && status !== "complete") state = "incomplete"
  return { name: part.name, args: part.args, summary, state }
}

/** Whether a `next` call moved the study on, as a refused one answers with the reason. */
function movedOn(call: TimelineCall): boolean {
  if (!call.summary) return call.state !== "incomplete"
  return call.summary.includes('"handed_over_to"')
}

function reportState({ outcome, partial, dry_run_ok }: BranchReportPart): BranchState {
  if (outcome !== "reported") return outcome
  // The submit gate does not count such a review, whatever its dry run said.
  if (partial) return "cut-short"
  if (dry_run_ok == null) return "done"
  return dry_run_ok ? "passed" : "dry-run-failed"
}

/** A branch before its report, failed if its call returned without one. */
function unreportedState(call: TimelineCall, status: TurnView["status"]): BranchState {
  if (call.summary) return "failed"
  return status === "streaming" ? "running" : "stopped"
}

/** The rows of one reply's work, each branch and watch under the call that started it. */
export function timelineOf(
  view: TurnView,
  { watches = [], lastReply = false }: { watches?: Watch[]; lastReply?: boolean } = {},
): TimelineRow[] {
  const rows: TimelineRow[] = []
  const title = view.step?.node.title
  if (view.step && title) rows.push({ kind: "step", id: view.step.id, title })

  const branches = new Map<string, BranchRow>()
  for (const part of view.parts) {
    if (part.type === "branch-report") {
      const branch = branches.get(part.call_id)
      if (!branch) continue
      branch.report = part
      branch.state = reportState(part)
      continue
    }
    if (part.type !== "tool-call") continue
    const into = (part.parent_id && branches.get(part.parent_id)?.rows) || rows
    const call = callOf(part, view.status)
    if (part.target?.edge === "spawn") {
      const branch: BranchRow = {
        kind: "branch",
        id: part.id,
        title: part.target.node.title ?? part.name,
        state: unreportedState(call, view.status),
        call,
        rows: [],
        report: null,
      }
      branches.set(part.id, branch)
      into.push(branch)
    } else if (part.target?.edge === "next" && movedOn(call)) {
      into.push({ kind: "handover", id: part.id, title: part.target.node.title })
    } else {
      into.push({ kind: "tool", id: part.id, call })
    }
    for (const { monitor, callId } of watches) {
      if (callId === part.id) into.push({ kind: "watch", id: monitor.id, monitor })
    }
  }
  const next = view.step?.next?.title
  const waits = watches.some(({ monitor }) => monitor.kind === "run" && isLiveWatch(monitor))
  if (lastReply && view.status !== "streaming" && next && waits) {
    rows.push({ kind: "waiting", title: next })
  }
  return rows
}

/** The tool rows, nested ones included. */
export function toolCount(rows: TimelineRow[]): number {
  return rows.reduce((n, row) => {
    if (row.kind === "tool") return n + 1
    return row.kind === "branch" ? n + toolCount(row.rows) : n
  }, 0)
}
