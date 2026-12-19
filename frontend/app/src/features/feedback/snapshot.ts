/** The transcript attached to a local-mode report, built from the open session's view. */
import type { AgentSessionView } from "@/lib/api/types"

const STRING_MAX = 2000
export const SNAPSHOT_MAX_BYTES = 256 * 1024

export interface Snapshot {
  [key: string]: unknown
  version: 1
  node_models: Record<string, string>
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
  // Size each message once: the array's JSON is its items joined by commas, so the
  // total drops by one item plus its comma per discarded message.
  const sizes = messages.map(size)
  let total = size({ version: 1, node_models: view.node_models, messages: [] }) + sizes.length - 1
  for (const s of sizes) total += s
  let start = 0
  while (start < messages.length && total > SNAPSHOT_MAX_BYTES) total -= sizes[start++] + 1
  return { version: 1, node_models: view.node_models, messages: messages.slice(start) }
}
