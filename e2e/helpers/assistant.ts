/**
 * A stubbed assistant session for journeys on a stack without an LLM key.
 *
 * The session view is a snapshot holding only the user turn, and the reply arrives as a live
 * stream frame afterwards: a session this browser has not watched is seeded without applying,
 * so a layout part must come as a frame to act on the stage.
 */
import { randomUUID } from "node:crypto"
import type { Page } from "@playwright/test"

/** The session's name, the user's prompt and the parts of the assistant reply. */
export interface AssistantReplyStub {
  projectId: string
  name: string
  prompt: string
  parts: object[]
}

const frame = (name: string, id: string, data: object) =>
  `id: ${id}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`

/**
 * Routes one session of `projectId` whose reply is held back. Returns the function that
 * releases the reply's stream frame.
 */
export async function stubAssistantReply(
  page: Page,
  { projectId, name, prompt, parts }: AssistantReplyStub,
): Promise<() => void> {
  const sessionId = randomUUID()
  const now = new Date().toISOString()
  const session = {
    id: sessionId,
    name,
    model: null,
    project_id: projectId,
    created_at: now,
    updated_at: now,
  }
  const user = {
    id: randomUUID(),
    role: "user",
    parts: { version: 1, parts: [{ type: "text", text: prompt }] },
    parts_seq: "0",
    active: true,
    status: "complete",
    created_at: now,
    input_tokens: null,
    output_tokens: null,
    cache_read_tokens: null,
    cache_write_tokens: null,
  }
  const reply = { ...user, id: randomUUID(), role: "assistant", parts: { version: 1, parts } }

  // The panel only asks for sessions once the version endpoint says the agent is ready.
  await page.route(/\/api\/v1\/version\/$/, async (route) => {
    const response = await route.fetch()
    const body = (await response.json()) as Record<string, unknown>
    await route.fulfill({ response, json: { ...body, agent: "ready" } })
  })
  await page.route(/\/api\/v1\/agent\/sessions\/(\?.*)?$/, (route) =>
    route.fulfill({ json: [session] }),
  )
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}$`), (route) =>
    route.fulfill({ json: { ...session, messages: [user], monitors: [], seq: "1-0" } }),
  )
  let release!: () => void
  const released = new Promise<void>((resolve) => (release = resolve))
  // The settling frame comes after the snapshot's seq. A long retry keeps the browser from
  // reconnecting when the finite body ends.
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}/stream`), async (route) => {
    await released
    await route.fulfill({
      status: 200,
      headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
      body: `retry: 600000\n\n${frame("message", "2-0", { event: "message", message: reply })}`,
    })
  })
  return release
}
