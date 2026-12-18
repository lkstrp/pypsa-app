import { isTerminalRun } from "@/lib/api/queries"
import type { AgentMessageResponse } from "@/lib/api/types"
import { batchStates, openBatch } from "./ask"
import { liveReply } from "./turn"

/** The phrase while an ask batch waits on the user. */
export const WAITING_PHRASE = "waiting for you"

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
  if (openBatch(messages, batchStates(messages))) return { phrase: WAITING_PHRASE, busy: false }
  if (monitors.some((m) => m.kind === "run" && m.run_status && !isTerminalRun(m.run_status))) {
    return { phrase: "watching the run", busy: true }
  }
  return { phrase: "ready", busy: false }
}
