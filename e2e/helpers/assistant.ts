/**
 * A stubbed assistant session for journeys on a stack without an LLM key.
 *
 * The session view holds only the user turn and the reply arrives as a stream frame, because a
 * session this browser has not watched is seeded without applying, so a layout part must be a frame.
 */
import { randomUUID } from "node:crypto"
import type { Page, Route } from "@playwright/test"

/** One message of a stubbed session; the rest of the wire shape is filled in. */
export interface StubMessage {
  role: "user" | "assistant" | "event"
  parts: object[]
  status?: "complete" | "streaming" | "error" | "cancelled" | "interrupted"
  failure?: { kind: string; message: string; status?: number } | null
  /** Input and output tokens, which give the turn its usage footer. */
  tokens?: { input: number; output: number }
}

/** The session's name, the user's prompt and the parts of the assistant reply. */
export interface AssistantReplyStub {
  projectId: string
  name: string
  prompt: string
  parts: object[]
}

/**
 * A fixed thread: `agent` defaults to ready and `study` loads the study skill with that
 * study as the session's.
 */
export interface AssistantSessionStub {
  projectId: string
  name: string
  messages: StubMessage[]
  monitors?: object[]
  agent?: "ready" | "unconfigured"
  study?: object
}

const frame = (name: string, id: string, data: object) =>
  `id: ${id}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`

const wireMessage = (
  { role, parts, status = "complete", failure = null, tokens }: StubMessage,
  now: string,
) => ({
  id: randomUUID(),
  role,
  parts: { version: 1, parts },
  parts_seq: "0",
  active: true,
  status,
  failure,
  created_at: now,
  input_tokens: tokens?.input ?? null,
  output_tokens: tokens?.output ?? null,
  cache_read_tokens: null,
  cache_write_tokens: null,
})

interface Routing {
  projectId: string
  name: string
  messages: object[]
  monitors: object[]
  agent: "ready" | "unconfigured"
  study?: object
  /** Answers the session's stream request. */
  stream: (route: Route, sessionId: string) => Promise<void>
  /** Whether the sessions list holds the session. */
  listed: boolean
}

/** Routes the version endpoint, the sessions list, the session view and its stream. */
async function routeSession(page: Page, r: Routing): Promise<{ sessionId: string }> {
  const sessionId = randomUUID()
  const now = new Date().toISOString()
  const session = {
    id: sessionId,
    name: r.name,
    project_id: r.projectId,
    created_at: now,
    updated_at: now,
  }
  // The panel only asks for sessions once the version endpoint says the agent is ready.
  await page.route(/\/api\/v1\/version\/$/, async (route) => {
    const response = await route.fetch()
    const body = (await response.json()) as Record<string, unknown>
    await route.fulfill({
      response,
      json: {
        ...body,
        agent: r.agent,
      },
    })
  })
  // A list narrowed to another project gets nothing, so that project opens no stubbed session.
  await page.route(/\/api\/v1\/agent\/sessions\/(\?.*)?$/, (route) => {
    const filter = new URL(route.request().url()).searchParams.get("filter_q")
    const mine = !filter || filter.includes(r.projectId)
    return route.fulfill({ json: r.listed && mine ? [session] : [] })
  })
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}$`), (route) =>
    route.fulfill({
      json: {
        ...session,
        messages: r.messages,
        monitors: r.monitors,
        ...(r.study && { skills: ["study"] }),
        seq: "1-0",
      },
    }),
  )
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}/study$`), (route) =>
    route.fulfill({ json: { study: r.study ?? null } }),
  )
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}/stream`), (route) =>
    r.stream(route, sessionId),
  )
  return { sessionId }
}

/**
 * Routes one session of `projectId` with a fixed thread. The stream stays open and sends no
 * frame, so the thread shows as seeded. An empty `messages` lists no session at all.
 */
export async function stubAssistantSession(
  page: Page,
  { projectId, name, messages, monitors = [], agent = "ready", study }: AssistantSessionStub,
): Promise<{ sessionId: string }> {
  const now = new Date().toISOString()
  return routeSession(page, {
    projectId,
    name,
    messages: messages.map((m) => wireMessage(m, now)),
    monitors,
    agent,
    study,
    listed: messages.length > 0,
    stream: () => new Promise<void>(() => {}),
  })
}

/**
 * Routes one session of `projectId` whose reply is held back. Returns the function that
 * releases the reply's stream frame.
 */
export async function stubAssistantReply(
  page: Page,
  { projectId, name, prompt, parts }: AssistantReplyStub,
): Promise<() => void> {
  const now = new Date().toISOString()
  const user = wireMessage({ role: "user", parts: [{ type: "text", text: prompt }] }, now)
  const reply = wireMessage({ role: "assistant", parts }, now)
  let release!: () => void
  const released = new Promise<void>((resolve) => (release = resolve))
  // The settling frame comes after the snapshot's seq. A long retry keeps the browser from
  // reconnecting when the finite body ends.
  await routeSession(page, {
    projectId,
    name,
    messages: [user],
    monitors: [],
    agent: "ready",
    listed: true,
    stream: async (route) => {
      await released
      await route.fulfill({
        status: 200,
        headers: {
          "content-type": "text/event-stream",
          "cache-control": "no-cache",
        },
        body: `retry: 600000\n\n${frame("message", "2-0", { event: "message", message: reply })}`,
      })
    },
  })
  return release
}
