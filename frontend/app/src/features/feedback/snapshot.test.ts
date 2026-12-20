import { describe, expect, it } from "vitest"
import type { AgentSessionView } from "@/lib/api/types"
import { SNAPSHOT_MAX_BYTES, buildSnapshot } from "./snapshot"

const bytes = (v: unknown) => new TextEncoder().encode(JSON.stringify(v)).length

const view = (n: number): AgentSessionView => ({
  id: "s1",
  name: "chat",
  node_models: {},
  project_id: "p1",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
  seq: "0",
  study: false,
  monitors: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  messages: Array.from({ length: n }, (_, i) => ({
    id: `m${i}`,
    role: "user",
    status: "complete",
    active: true,
    created_at: "2026-01-01T00:00:00Z",
    parts_seq: "0",
    // Equal-sized multi-byte texts, the last digit marks the order.
    parts: { version: 1, parts: [{ type: "text", text: `${i % 10}${"é".repeat(1499)}` }] },
  })),
})

describe("buildSnapshot", () => {
  it("keeps the newest messages that fit, and one more would not", () => {
    const snap = buildSnapshot(view(400))
    const kept = snap.messages.length
    expect(kept).toBeGreaterThan(0)
    expect(kept).toBeLessThan(400)
    expect(snap.messages.at(-1)?.parts).toMatchObject({
      parts: [{ text: expect.stringMatching(/^9/) }],
    })
    expect(bytes(snap)).toBeLessThanOrEqual(SNAPSHOT_MAX_BYTES)
    const { messages } = buildSnapshot(view(1))
    expect(bytes({ ...snap, messages: [...messages, ...snap.messages] })).toBeGreaterThan(
      SNAPSHOT_MAX_BYTES,
    )
  })

  it("keeps a small transcript whole", () => {
    expect(buildSnapshot(view(3)).messages).toHaveLength(3)
  })
})
