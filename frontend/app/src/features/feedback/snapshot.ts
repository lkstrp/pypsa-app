/** The transcript attached to a local-mode report, built from the open session's view. */
import type { AgentSessionView } from "@/lib/api/types"

export const STRING_MAX = 2000
export const SNAPSHOT_MAX_BYTES = 256 * 1024

export interface Snapshot {
  [key: string]: unknown
  version: 1
  model: string | null
  messages: { role: string; status: string; parts: unknown }[]
}

function cut(value: unknown): unknown {
  if (typeof value === "string")
    return value.length > STRING_MAX ? value.slice(0, STRING_MAX) : value
  if (Array.isArray(value)) return value.map(cut)
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, cut(v)]))
  }
  return value
}

const size = (value: unknown) => new TextEncoder().encode(JSON.stringify(value)).length

/** Messages with every string cut to 2000 chars, the oldest dropped until the JSON fits 256 KB. */
export function buildSnapshot(view: AgentSessionView): Snapshot {
  const messages = (view.messages ?? []).map((m) => ({
    role: m.role,
    status: m.status,
    parts: cut(m.parts),
  }))
  const snapshot: Snapshot = { version: 1, model: view.model, messages }
  while (snapshot.messages.length > 0 && size(snapshot) > SNAPSHOT_MAX_BYTES) {
    snapshot.messages = snapshot.messages.slice(1)
  }
  return snapshot
}
