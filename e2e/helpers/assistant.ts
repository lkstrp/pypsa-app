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
  /** The graph step the message belongs to, and the one a `next` edge leads to. */
  step?: {
    id: string
    node: { id: string; title: string | null }
    next: { id: string; title: string | null } | null
  }
  /** When the reply settled, which gives it a duration. */
  completed_at?: string
}

/** The session's name, the user's prompt and the parts of the assistant reply. */
export interface AssistantReplyStub {
  projectId: string
  name: string
  prompt: string
  parts: object[]
}

/** A fixed thread, with `agent` ready by default. */
export interface AssistantSessionStub {
  projectId: string
  name: string
  messages: StubMessage[]
  monitors?: object[]
  agent?: "ready" | "unconfigured"
}

const frame = (name: string, id: string, data: object) =>
  `id: ${id}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`

const wireMessage = (
  { role, parts, status = "complete", failure = null, tokens, step, completed_at }: StubMessage,
  now: string,
  id: string = randomUUID(),
) => ({
  id,
  role,
  parts: { version: 1, parts },
  parts_seq: "0",
  active: true,
  status,
  failure,
  created_at: now,
  completed_at: completed_at ?? null,
  step: step ?? null,
  input_tokens: tokens?.input ?? null,
  output_tokens: tokens?.output ?? null,
  cache_read_tokens: null,
  cache_write_tokens: null,
})

interface Routing {
  projectId: string
  name: string
  /** Read on every session view, so a timeline's snapshot follows its frames. */
  messages: () => object[]
  /** The view's log cursor; fixed at the first frame id by default. */
  seq?: () => string
  monitors: object[]
  agent: "ready" | "unconfigured"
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
        messages: r.messages(),
        monitors: r.monitors,
        seq: r.seq?.() ?? "1-0",
      },
    }),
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
  { projectId, name, messages, monitors = [], agent = "ready" }: AssistantSessionStub,
): Promise<{ sessionId: string }> {
  const now = new Date().toISOString()
  const rows = messages.map((m) => wireMessage(m, now))
  return routeSession(page, {
    projectId,
    name,
    messages: () => rows,
    monitors,
    agent,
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
    messages: () => [user],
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

type WireRow = ReturnType<typeof wireMessage>

/** A message as a timeline sends it, where `id` is what its `part` frames address. */
export interface TimelineMessage extends StubMessage {
  id: string
}

/** A session whose stream frames the test sends one batch at a time. */
export interface AssistantTimeline {
  sessionId: string
  /** Puts a settled message in the snapshot without a frame; call before the page loads. */
  seed(message: TimelineMessage): void
  /** Sends a `message` frame: a new row, or the replacement of the row with the same id. */
  message(message: TimelineMessage): Promise<void>
  /** Sends a `part` frame that sets one part of the row `messageId`. */
  part(messageId: string, index: number, part: object): Promise<void>
  /** Resolves once the snapshot holds every frame delivered so far, for a reload to read. */
  synced(): Promise<void>
}

/**
 * Routes one session whose stream the test drives. A route cannot write a body in pieces, so each
 * batch of frames ends its response and the browser reconnects after `retry` ms. The snapshot it
 * then reads holds exactly the frames delivered, with the last one's id as its `seq`. Each call
 * resolves once its frame has been written to a response.
 */
export async function stubAssistantTimeline(
  page: Page,
  { projectId, name }: Pick<AssistantReplyStub, "projectId" | "name">,
): Promise<AssistantTimeline> {
  const now = new Date().toISOString()
  const rows: WireRow[] = []
  let seq = 1
  let next = 1
  const queue: { id: number; event: string; data: object; apply: () => void; done: () => void }[] =
    []
  const delivered: typeof queue = []
  let wake: (() => void) | null = null
  const syncs: (() => void)[] = []

  const enqueue = (event: string, data: object, apply: () => void) =>
    new Promise<void>((done) => {
      queue.push({ id: 0, event, data, apply, done })
      wake?.()
    })
  const upsert = (message: TimelineMessage) => {
    const row = wireMessage(message, now, message.id)
    const at = rows.findIndex((r) => r.id === message.id)
    if (at >= 0) rows[at] = row
    else rows.push(row)
    return row
  }

  const { sessionId } = await routeSession(page, {
    projectId,
    name,
    messages: () => rows,
    seq: () => `${seq}-0`,
    monitors: [],
    agent: "ready",
    listed: true,
    stream: async (route) => {
      // The reconnect after a batch is the point where the snapshot may hold it: the snapshot
      // read on opening a response must still lack that response's own frames.
      for (const item of delivered.splice(0)) {
        item.apply()
        seq = item.id
      }
      for (const resolve of syncs.splice(0)) resolve()
      while (queue.length === 0) await new Promise<void>((resolve) => (wake = resolve))
      wake = null
      const batch = queue.splice(0)
      delivered.push(...batch)
      let body = "retry: 1000\n\n"
      for (const item of batch) {
        item.id = ++next
        body += frame(item.event, `${item.id}-0`, item.data)
      }
      await route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
        body,
      })
      for (const item of batch) item.done()
    },
  })

  return {
    sessionId,
    synced: () =>
      delivered.length === 0 ? Promise.resolve() : new Promise<void>((r) => syncs.push(r)),
    seed: (message) => void upsert(message),
    message: (message) => {
      const row = wireMessage(message, now, message.id)
      return enqueue("message", { event: "message", message: row }, () => void upsert(message))
    },
    part: (messageId, index, part) =>
      enqueue("part", { event: "part", message_id: messageId, index, part }, () => {
        const row = rows.find((r) => r.id === messageId)
        if (row) {
          const parts = [...row.parts.parts]
          parts[index] = part
          row.parts = { version: 1, parts }
        }
      }),
  }
}
