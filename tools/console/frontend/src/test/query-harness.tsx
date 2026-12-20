/**
 * Minimal rig for exercising the hooks in lib/api/queries, a QueryClient with
 * retries off, and a fetch stub that records what was asked for. Tests assert
 * on the request that went out, which is where the interesting behaviour of
 * that module lives.
 */
import type { ReactNode } from "react"
import { MemoryRouter } from "react-router"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act } from "@testing-library/react"
import { vi } from "vitest"
import type { components, paths } from "@/lib/api/schema"

type SchemaKey = keyof paths & string

/** "/api/sessions/{session_id}/turns" → `/api/sessions/${string}/turns` */
type PatternOf<K extends string> = K extends `${infer Head}{${string}}${infer Tail}`
  ? `${Head}${string}${PatternOf<Tail>}`
  : K

/**
 * The schema key(s) a concrete path resolves to. An exact key wins outright,
 * otherwise every template-matching key contributes.
 */
type MatchKey<S extends string> = S extends SchemaKey
  ? S
  : { [K in SchemaKey]: S extends PatternOf<K> ? K : never }[SchemaKey]

type JsonBody<R> = R extends { content: { "application/json": infer B } } ? B : never

type SuccessBody<Op> = Op extends { responses: infer R }
  ? { [C in Extract<keyof R, 200 | 201 | 202 | 204>]: JsonBody<R[C]> }[Extract<
      keyof R,
      200 | 201 | 202 | 204
    >]
  : never

/** GET 200 body of a key, or for a key with no GET, the other methods' 2xx bodies. */
type BodyOfKey<K extends SchemaKey> = [SuccessBody<paths[K]["get"]>] extends [never]
  ? SuccessBody<paths[K]["put"] | paths[K]["post"] | paths[K]["delete"] | paths[K]["patch"]>
  : SuccessBody<paths[K]["get"]>

/** `S` when it resolves to at least one schema key, `never` otherwise. */
export type ApiPath<S extends string> = [MatchKey<S>] extends [never] ? never : S

/** The schema-permitted response body for a concrete path, `never` for a typo. */
export type RouteBody<S extends string> = MatchKey<S> extends infer K
  ? K extends SchemaKey
    ? BodyOfKey<K>
    : never
  : never

/**
 * Complete bodies for the requests almost every mounted page makes, so tests
 * can route them schema-complete and override only the fields they exercise.
 */
export const SESSION_ROW: components["schemas"]["SessionRow"] = {
  id: "s1",
  name: "session one",
  source: "app",
  user_hash: null,
  stage: "bundle",
  outcome: { kind: "finished", label: "Finished" },
  signals: [],
  turns: 1,
  last_activity: "2026-01-01T00:00:00Z",
  batch: null,
  interview: null,
  eval: false,
}

export const CONVERSATION_TURN: components["schemas"]["ConversationTurn"] = {
  index: 0,
  trace_id: "t1",
  message_id: "m1",
  started_at: "2026-01-01T00:00:00Z",
  duration_ms: 1200,
  model_calls: 2,
  tool_calls: 0,
  tool_errors: 0,
  failed: false,
  prompt_kind: "user",
  model: "gpt-test",
  items: [
    { type: "user_text", text: "hello" },
    { type: "assistant_text", text: "hi there" },
  ],
}

export const CONVERSATION: components["schemas"]["Conversation"] = {
  session_id: "s1",
  level: "content",
  turns: [CONVERSATION_TURN],
}

export const SESSION_DETAIL: components["schemas"]["SessionDetail"] = {
  row: SESSION_ROW,
  record: {
    session_id: "s1",
    name: "session one",
    source: "app",
    user_hash: null,
    project_hash: null,
    model: "gpt-test",
    level: "content",
    stage: "bundle",
    turns: 1,
    model_calls: 2,
    tool_calls: 0,
    tool_errors: 0,
    input_tokens: 100,
    output_tokens: 50,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    cache_hit_rate: null,
    cost_eur: 0.84,
    duration_s: 1.2,
    first_activity: "2026-01-01T00:00:00Z",
    last_activity: "2026-01-01T00:00:00Z",
    tile: null,
    answers: [],
    regenerates: 0,
    reports: [],
    runs: [],
    signals: [],
    ending: null,
    eval: null,
  },
  can_act: true,
  in_queue: false,
  label: null,
}

export const CONNECTIONS: components["schemas"]["Connections"] = {
  app_url: "http://localhost:8000",
  app_version: "1.4.2+gabc",
  admin: true,
  app_error: null,
  telemetry: [
    { source: "pypsa-app", level: "content", last_seen: "2026-02-01T09:00:00Z" },
    { source: "staging", level: "metadata", last_seen: "2026-02-01T08:00:00Z" },
  ],
  sim_key_set: true,
  judge_key_set: true,
  receiver_token_set: false,
  untrusted_senders_week: 4,
}

export const PERSONA: components["schemas"]["Persona"] = {
  key: "wind-farm-de",
  kind: "study",
  label: "study: wind capacity expansion (DE)",
  topic: "wind capacity expansion",
  country: "DE",
  slug: "wind-farm-de",
  opener: "I want to explore wind capacity expansion in Germany.",
  has_followup: false,
}

export interface RecordedRequest {
  method: string
  path: string
  /** Full URL, for the tests that assert on query params. */
  url: string
  body: unknown
}

export interface FetchStub {
  requests: RecordedRequest[]
  /** Queue one response for the next request. Falls back to a route, then `{}` with 200. */
  reply: (body: unknown, status?: number) => void
  /**
   * Standing response for a path, for the queries a component makes on mount.
   * Bodies are checked against the OpenAPI schema of the matched path. An
   * explicit status (error bodies) or a function body (endpoints that answer
   * differently per query param) opts out.
   */
  route: {
    <S extends string>(path: S & ApiPath<S>, body: RouteBody<S>): void
    (path: string, body: unknown, status: number): void
    (path: string, body: (request: RecordedRequest) => unknown, status?: number): void
    /** Raw-`Response` branch, answering the path with `response` verbatim
     * (untouched status/headers/body), for routes whose body isn't JSON -
     * an SSE stream, for instance. */
    (path: string, response: Response): void
  }
  last: () => RecordedRequest | undefined
}

export function stubFetch(): FetchStub {
  const requests: RecordedRequest[] = []
  const queued: { body: unknown; status: number }[] = []
  const routes = new Map<string, { body: unknown; status: number }>()
  const rawRoutes = new Map<string, Response>()

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: Request | string, init?: RequestInit) => {
      const request = typeof input === "string" ? new Request(input, init) : input
      let body: unknown = null
      try {
        const text = await request.clone().text()
        body = text ? JSON.parse(text) : null
      } catch {
        body = null // FormData and other non-JSON bodies
      }
      const path = new URL(request.url).pathname
      const recorded = { method: request.method, path, url: request.url, body }
      requests.push(recorded)

      const raw = rawRoutes.get(path)
      if (raw) return raw.clone()

      const next = queued.shift() ?? routes.get(path) ?? { body: {}, status: 200 }
      const resolved =
        typeof next.body === "function"
          ? (next.body as (request: RecordedRequest) => unknown)(recorded)
          : next.body
      return new Response(next.status === 204 ? null : JSON.stringify(resolved), {
        status: next.status,
        headers: { "content-type": "application/json" },
      })
    }),
  )

  return {
    requests,
    reply: (body, status = 200) => queued.push({ body, status }),
    route: (path: string, body: unknown, status = 200) => {
      if (body instanceof Response) {
        rawRoutes.set(path, body)
        return
      }
      routes.set(path, { body, status })
    },
    last: () => requests.at(-1),
  }
}

export interface FakeEventSource {
  readonly url: string
  closed: boolean
  addEventListener: (type: string, listener: (event: MessageEvent) => void) => void
  removeEventListener: (type: string, listener: (event: MessageEvent) => void) => void
  close: () => void
  /** Test-only, fires a named SSE event (`open`, `error`, `span`, ...) at this instance. */
  emit: (type: string, data?: unknown) => void
}

export interface EventSourceStub {
  instances: FakeEventSource[]
  last: () => FakeEventSource | undefined
}

/**
 * Stubs the global `EventSource` with a minimal recording fake. Every
 * `new EventSource(url)` a component makes is tracked in `instances`, and
 * the test fires named SSE events at it directly - there is no real stream
 * to drive it from.
 */
export function stubEventSource(): EventSourceStub {
  const instances: FakeEventSource[] = []

  class FakeEventSourceImpl implements FakeEventSource {
    readonly url: string
    closed = false
    private readonly listeners = new Map<string, Set<(event: MessageEvent) => void>>()

    constructor(url: string) {
      this.url = url
      instances.push(this)
    }

    addEventListener(type: string, listener: (event: MessageEvent) => void) {
      let set = this.listeners.get(type)
      if (!set) {
        set = new Set()
        this.listeners.set(type, set)
      }
      set.add(listener)
    }

    removeEventListener(type: string, listener: (event: MessageEvent) => void) {
      this.listeners.get(type)?.delete(listener)
    }

    close() {
      this.closed = true
    }

    emit(type: string, data: unknown = {}) {
      const event = { data: JSON.stringify(data) } as MessageEvent
      for (const listener of this.listeners.get(type) ?? []) listener(event)
    }
  }

  vi.stubGlobal("EventSource", FakeEventSourceImpl)

  return {
    instances,
    last: () => instances.at(-1),
  }
}

export function testQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  })
}

/** Refetches every query and lets the result render, for testing a failed background refetch. */
export async function refetchAll(client: QueryClient): Promise<void> {
  await act(async () => {
    await client.refetchQueries()
    await new Promise((resolve) => setTimeout(resolve, 50))
  })
}

export function wrapper(client: QueryClient, initialEntries: string[] = ["/"]) {
  return ({ children }: { children: ReactNode }) => (
    <MemoryRouter initialEntries={initialEntries}>
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </MemoryRouter>
  )
}
