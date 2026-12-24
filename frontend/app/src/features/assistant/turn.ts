import type {
  AgentMessageResponse,
  MessageFailure,
  MessagePart,
  MessageStep,
  TokenUsage,
  TurnOutcome,
} from "@/lib/api/types"

/** One turn as `ChatMessage` renders it, built from a view row. */
export interface TurnView {
  id: string
  sessionId: string
  role: "user" | "assistant" | "event"
  parts: MessagePart[]
  status: "streaming" | TurnOutcome
  createdAt?: string
  completedAt?: string | null
  /** The graph step the message belongs to. */
  step?: MessageStep | null
  usage?: TokenUsage | null
  error?: string | null
  /** The error is the provider refusing the model settings, so no Retry and a
   * pointer to the settings instead. */
  configError?: boolean
  /** The turn was refused for the budget, so a link to the usage replaces Retry. */
  budgetRefusal?: boolean
  /** The turn's cost in micro-units, null when unpriced. */
  cost?: number | null
  /** Position among the last reply's completed versions, set only while it has two or more. */
  versionIndex?: number | null
  versionCount?: number | null
}

/** The plain text of a turn, tool calls and report links left out. */
export function partsText(parts: MessagePart[]): string {
  return parts.map((p) => (p.type === "text" ? p.text : "")).join("")
}

/** Provider statuses a model setting can fix, a 400 left out since no setting fixes a malformed request. */
const SETTINGS_STATUSES = new Set([401, 403, 404])

/** A provider refusal the model settings, not the turn, are to blame for. */
export function isSettingsRefusal(failure: MessageFailure | null | undefined): boolean {
  if (failure?.kind !== "provider" || failure.status == null) return false
  return SETTINGS_STATUSES.has(failure.status)
}

/** The last assistant row still open, which is the reply in flight. */
export function liveReply(messages: AgentMessageResponse[]): AgentMessageResponse | undefined {
  return messages.findLast(
    (m) => m.role === "assistant" && (m.status === "queued" || m.status === "streaming"),
  )
}

/** A handover's note, which the dot of the step it opened already says. */
export function repeatsStepDot(
  message: AgentMessageResponse,
  previous: AgentMessageResponse | undefined,
): boolean {
  if (message.role !== "event" || !message.step?.node.title || !previous) return false
  if (message.step.id === previous.step?.id) return false
  return (message.parts.parts ?? []).every((p) => p.type === "text")
}

/** The run chips each event row leaves out by message id, null where the row drops. */
export function coveredChips(messages: AgentMessageResponse[]): Map<string, string | null> {
  const listed = new Set<string>()
  const covered = new Map<string, string | null>()
  for (const message of messages) {
    const parts = message.parts.parts ?? []
    if (message.role === "event") {
      const chips = parts.flatMap((p) => (p.type === "run-ref" ? [p.run_id] : []))
      const hidden = chips.filter((id) => listed.has(id))
      // Joined to a string, so a memoized row keeps it.
      if (hidden.length > 0)
        covered.set(message.id, hidden.length < chips.length ? hidden.join(" ") : null)
    }
    for (const part of parts)
      if (part.type === "change-card") for (const run of part.runs) listed.add(run.run_id)
  }
  return covered
}

/** The per-message actions a row offers. */
export interface MessageActions {
  regenerate: boolean
  setVersion: boolean
}

/**
 * Which actions the row at `index` offers, `last` being the last row's index.
 * The version arrows stay offered while busy, and `versionPending` disables them.
 */
export function messageActions(
  message: AgentMessageResponse,
  index: number,
  last: number,
  { busy, live }: { busy: boolean; live: boolean },
): MessageActions {
  const regenerate =
    !busy &&
    !live &&
    index === last &&
    message.role === "assistant" &&
    (message.status === "complete" ||
      message.status === "error" ||
      message.status === "interrupted" ||
      message.status === "cancelled") &&
    !isSettingsRefusal(message.failure) &&
    message.failure?.kind !== "budget"
  const setVersion = !live && index === last && message.version_count != null
  return { regenerate, setVersion }
}

/** A view row as a TurnView. A queued reply is in flight like a streaming one. */
export function toTurnView(message: AgentMessageResponse, sessionId: string): TurnView {
  const { input_tokens, output_tokens, cache_read_tokens, cache_write_tokens } = message
  return {
    id: message.id,
    sessionId,
    role: message.role,
    parts: message.parts.parts ?? [],
    status: message.status === "queued" ? "streaming" : message.status,
    createdAt: message.created_at,
    completedAt: message.completed_at,
    step: message.step,
    error: message.failure?.message,
    configError: isSettingsRefusal(message.failure),
    budgetRefusal: message.failure?.kind === "budget",
    cost: message.cost ?? null,
    versionIndex: message.version_index,
    versionCount: message.version_count,
    usage:
      input_tokens != null && output_tokens != null
        ? {
            input_tokens,
            output_tokens,
            cache_read_tokens: cache_read_tokens ?? 0,
            cache_write_tokens: cache_write_tokens ?? 0,
          }
        : null,
  }
}

const views = new WeakMap<AgentMessageResponse, TurnView>()

/**
 * The TurnView of a row, the same object while the row is, so `ChatMessage`'s memo holds across stream writes.
 */
export function turnViewOf(message: AgentMessageResponse, sessionId: string): TurnView {
  let view = views.get(message)
  if (!view) {
    view = toTurnView(message, sessionId)
    views.set(message, view)
  }
  return view
}
