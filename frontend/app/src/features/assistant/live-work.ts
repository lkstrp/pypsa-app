/** What is still going on in a chat: its watches, the replies they belong to and its live branches. */
import { useMemo } from "react"
import { isTerminalRun, useResolvedRun, useResolvedRunStates } from "@/lib/api/queries"
import type { AgentMessageResponse, MessagePart, MonitorResponse } from "@/lib/api/types"
import { formatClock } from "@/lib/format"
import { liveReply } from "./turn"

/** A monitor and the call that armed it. */
export interface Watch {
  monitor: MonitorResponse
  callId: string
}

export type LiveItem =
  | { kind: "branch"; rowId: string; messageId: string; name: string }
  /** `messageId` is null for a monitor no reply armed, which has no row. */
  | { kind: "monitor"; rowId: string; messageId: string | null; monitor: MonitorResponse }

/** Reads `run_status`, so pass monitors from `useResolvedMonitors`. */
export function isLiveWatch({ state, run_status }: MonitorResponse): boolean {
  return state === "armed" && !(run_status && isTerminalRun(run_status))
}

/** `monitors` with each armed run watch caught up, as no frame follows a run's status change. */
export function useResolvedMonitors(monitors: MonitorResponse[] | undefined): MonitorResponse[] {
  const ids = (monitors ?? []).filter((m) => m.state === "armed").map((m) => m.subject_id)
  const runs = useResolvedRunStates(ids, { throwOnError: false })
  return useMemo(
    () =>
      (monitors ?? []).map((monitor) => {
        const run = monitor.state === "armed" ? runs[monitor.subject_id] : undefined
        if (!run) return monitor
        const settled_at = monitor.settled_at ?? run.completedAt
        return { ...monitor, run_status: run.status, settled_at }
      }),
    [monitors, runs],
  )
}

/** The call of a reply that armed `monitor`, undefined if the reply did not. */
function armingCall(parts: MessagePart[], monitor: MonitorResponse): string | undefined {
  const calls = parts.flatMap((p) => (p.type === "tool-call" ? [p] : []))
  const subject = monitor.subject_id
  const watched = calls.findLast((c) => c.name === "monitor" && c.args?.subject_id === subject)
  if (watched) return watched.id
  const listed = parts.some(
    (p) => p.type === "change-card" && p.runs.some((r) => r.run_id === subject),
  )
  if (!listed) return undefined
  const starts = calls.filter((c) => c.name === "run_config" || c.name === "submit_bundle")
  return (starts.findLast((c) => c.summary.includes(subject)) ?? starts.at(-1))?.id
}

const sameWatches = (a: Watch[], b: Watch[]) =>
  a.length === b.length &&
  a.every(({ monitor, callId }, i) => monitor === b[i].monitor && callId === b[i].callId)

/**
 * Each monitor under the newest reply that armed it, keyed by message id. A list equal to its
 * one in `before` is that one, so a memoized row keeps it across stream writes.
 */
export function watchOwners(
  messages: AgentMessageResponse[],
  monitors: MonitorResponse[],
  before?: Map<string, Watch[]>,
): Map<string, Watch[]> {
  const owners = new Map<string, Watch[]>()
  for (const monitor of monitors) {
    for (let i = messages.length - 1; i >= 0; i--) {
      const message = messages[i]
      if (message.role !== "assistant") continue
      const callId = armingCall(message.parts.parts ?? [], monitor)
      if (!callId) continue
      owners.set(message.id, [...(owners.get(message.id) ?? []), { monitor, callId }])
      break
    }
  }
  for (const [id, watches] of owners) {
    const had = before?.get(id)
    if (had && sameWatches(had, watches)) owners.set(id, had)
  }
  return owners
}

/** The live reply's branches without a report yet, then the live watches in arming order. */
export function liveItems(
  messages: AgentMessageResponse[],
  monitors: MonitorResponse[],
): LiveItem[] {
  const reply = liveReply(messages)
  const parts = reply?.parts.parts ?? []
  const reported = new Set(parts.flatMap((p) => (p.type === "branch-report" ? [p.call_id] : [])))
  const branches = parts.flatMap((p): LiveItem[] => {
    if (!reply || p.type !== "tool-call" || p.target?.edge !== "spawn") return []
    if (p.summary || reported.has(p.id)) return []
    const name = p.target.node.title ?? p.name
    return [{ kind: "branch", rowId: p.id, messageId: reply.id, name }]
  })

  const owner = new Map<string, string>()
  for (const [messageId, watches] of watchOwners(messages, monitors)) {
    for (const { monitor } of watches) owner.set(monitor.id, messageId)
  }
  const watching = monitors.filter(isLiveWatch).map((monitor): LiveItem => ({
    kind: "monitor",
    rowId: monitor.id,
    messageId: owner.get(monitor.id) ?? null,
    monitor,
  }))
  return [...branches, ...watching]
}

/** A watch as it reads now. */
export function useWatch(monitor: MonitorResponse) {
  const run = useResolvedRun(monitor.subject_id, monitor.run_status, { throwOnError: false })
  const { jobsFinished, totalJobs } = run
  return {
    status: run.status,
    cancelling: run.cancelling,
    projectId: run.projectId,
    jobs: totalJobs ? `${jobsFinished ?? 0} of ${totalJobs} jobs` : null,
    clock: formatClock(monitor.started_at, monitor.settled_at),
  }
}
