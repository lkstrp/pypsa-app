import { isTerminalRun } from "@/lib/api/queries"
import type { AgentMessageResponse } from "@/lib/api/types"
import { batchStates, openBatch } from "./ask"
import { liveReply, partsText } from "./turn"

/** One ask and the rows that answer it, up to the next ask. */
export type Exchange = {
  key: string
  ask: AgentMessageResponse | undefined
  rows: AgentMessageResponse[]
}

/** Split the thread at each user row. Rows ahead of the first one form a `lead` exchange. */
export function groupExchanges(messages: AgentMessageResponse[]): Exchange[] {
  const out: Exchange[] = []
  for (const m of messages) {
    if (m.role === "user") {
      out.push({ key: m.id, ask: m, rows: [] })
      continue
    }
    let current = out.at(-1)
    if (!current) {
      current = { key: "lead", ask: undefined, rows: [] }
      out.push(current)
    }
    current.rows.push(m)
  }
  return out
}

const OUTCOME_MAX = 120

const firstLine = (text: string) =>
  text
    .split("\n")
    .map((l) => l.trim())
    .find(Boolean)

/** Drop heading, quote and list markers, emphasis, code ticks and link syntax. */
const stripMarkdown = (line: string) =>
  line
    .replace(/^(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)/, "")
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/[*_`~]/g, "")
    .trim()

/** The line a collapsed exchange shows for how it ended. */
export function exchangeOutcome(ex: Exchange): string {
  const last = ex.rows.findLast((r) => r.role === "assistant")
  if (!last) return "No reply"
  if (last.status === "cancelled") return "Stopped"
  if (last.status === "error") return "Failed"
  const line = stripMarkdown(firstLine(partsText(last.parts.parts ?? [])) ?? "")
  if (!line) return "No reply"
  return line.length > OUTCOME_MAX ? `${line.slice(0, OUTCOME_MAX - 1)}…` : line
}

/** The first line of what the user asked, a label for question-card answers, or a topic-start label for an empty ask. */
export function exchangeAsk(ex: Exchange): string {
  const parts = ex.ask?.parts.parts ?? []
  const text = firstLine(partsText(parts))
  if (text) return text
  if (parts.some((p) => p.type === "answer")) return "Answered questions"
  return "Started from a topic"
}

export type AssistantStatus = { phrase: string; busy: boolean }

const TOOL_PHRASES: Record<string, string> = {
  save_report: "writing the report",
  edit_report: "writing the report",
  run_python: "running code",
  run_shell: "running code",
  read_file: "reading the project",
  list_networks: "reading the project",
  write_file: "editing files",
}

/** The status phrase of the column header, by priority. */
export function assistantStatus(input: {
  messages: AgentMessageResponse[]
  monitors: { kind: string; run_status?: string | null }[]
  gated: boolean
}): AssistantStatus {
  const { messages, monitors, gated } = input
  if (gated) return { phrase: "not set up", busy: false }
  const live = liveReply(messages)
  if (live) {
    const running = live.parts.parts?.findLast((p) => p.type === "tool-call" && !p.summary)
    const phrase =
      running?.type === "tool-call" ? (TOOL_PHRASES[running.name] ?? "working") : "thinking"
    return { phrase, busy: true }
  }
  if (openBatch(messages, batchStates(messages))) return { phrase: "waiting for you", busy: false }
  if (monitors.some((m) => m.kind === "run" && m.run_status && !isTerminalRun(m.run_status))) {
    return { phrase: "watching the run", busy: true }
  }
  return { phrase: "ready", busy: false }
}
