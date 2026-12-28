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

/** The deployed graph of `tests/fixtures/graph_definition.json`, its long texts cut down. */
export const GRAPH_DEFINITION: components["schemas"]["GraphDefinition"] = {
  hash: "0bd5a122c827889c1fd0f3dc6fb064241523d2f3d05ad5723d46ab3507f493f0",
  nodes: [
    {
      id: "bundle_review",
      kind: "autonomous",
      entry: false,
      title: "Bundle review",
      description: "Reviews the study's bundle in a fresh context before submit and reports typed findings.",
      tier: "standard",
      model: "gpt-test",
      accepts: null,
      report: { fields: ["outcome", "findings", "dry_run_ok", "dry_run_tail", "plain_summary", "reason"], name: "BundleReviewReport" },
      facts: [],
      writes: ["bundle_hash", "study_id"],
      tools: ["bundle_review", "review_knowledge"],
      prose: "# Bundle review\n\nThe **bundle_review** prose.",
    },
    {
      id: "chat",
      kind: "interactive",
      entry: true,
      title: null,
      description: "Plain conversation with the assistant, also where a user lands on leaving a study.",
      tier: "standard",
      model: "gpt-test",
      accepts: { fields: ["watches", "study_id", "result_run_id", "verdict", "summary"], name: "StudyOutcome" },
      report: null,
      facts: [],
      writes: [],
      tools: ["exec", "runs", "documents", "charts", "networks", "stage", "knowledge", "policy", "backends", "feedback"],
      prose: "# About chat\n\nThe **chat** prose.",
    },
    {
      id: "diagnosis",
      kind: "autonomous",
      entry: false,
      title: "Diagnosis",
      description: "Works out why a failed run failed and prepares a dry-run-validated config fix.",
      tier: "standard",
      model: "gpt-test",
      accepts: { fields: ["run_id"], name: "Accepts" },
      report: { fields: ["outcome", "run_id", "cause", "cause_class", "evidence", "fix", "dry_run_ok", "dry_run_tail", "plain_summary", "status", "reason"], name: "DiagnosisReport" },
      facts: [],
      writes: [],
      tools: ["diagnosis"],
      prose: "# Diagnosis\n\nThe **diagnosis** prose.",
    },
    {
      id: "study_bundle",
      kind: "interactive",
      entry: false,
      title: "Bundle",
      description: "Writes, checks, reviews and submits the study's bundle once its specs pass.",
      tier: "standard",
      model: "gpt-test",
      accepts: { fields: ["watches"], name: "Watching" },
      report: null,
      facts: ["run_settled"],
      writes: [],
      tools: ["study_specs", "study_bundle", "knowledge", "policy", "documents", "charts", "networks", "exec", "backends", "stage", "feedback"],
      prose: "# Bundle\n\nThe **study_bundle** prose.",
    },
    {
      id: "study_change",
      kind: "interactive",
      entry: false,
      title: "Change",
      description: "Makes the study's changes in the project's checkout, tests them and starts the run on the user's Go, once its specs pass.",
      tier: "standard",
      model: "gpt-test",
      accepts: { fields: ["watches"], name: "Watching" },
      report: null,
      facts: ["run_settled"],
      writes: [],
      tools: ["study_specs", "study_change", "knowledge", "policy", "documents", "charts", "networks", "exec", "runs", "backends", "stage", "feedback"],
      prose: "# Change\n\nThe **study_change** prose.",
    },
    {
      id: "study_results",
      kind: "interactive",
      entry: false,
      title: "Results",
      description: "Reads the settled run of the study, writes its findings and closes the study.",
      tier: "standard",
      model: "gpt-test",
      accepts: { fields: ["watches", "run_id"], name: "SettledRun" },
      report: null,
      facts: ["study_path"],
      writes: [],
      tools: ["study_specs", "study_close", "knowledge", "policy", "documents", "charts", "networks", "exec", "runs", "backends", "stage", "feedback"],
      prose: "# Results\n\nThe **study_results** prose.",
    },
    {
      id: "study_scope",
      kind: "interactive",
      entry: false,
      title: "Scope",
      description: "Scopes the user's own case into settled specs, the first stage of a study.",
      tier: "standard",
      model: "gpt-test",
      accepts: { fields: ["watches", "topic", "settled"], name: "StudyStart" },
      report: null,
      facts: ["specs_ready", "study_controls", "exec_available"],
      writes: [],
      tools: ["study_specs", "knowledge", "policy", "documents", "networks", "stage", "feedback"],
      prose: "# Scope\n\nThe **study_scope** prose.",
    },
    {
      id: "watch",
      kind: "job",
      entry: false,
      title: null,
      description: "",
      tier: null,
      model: null,
      accepts: { fields: ["monitor_id"], name: "WatchBrief" },
      report: { fields: ["monitor_id", "wake", "note"], name: "WatchReport" },
      facts: [],
      writes: [],
      tools: [],
      prose: null,
    },
  ],
  edges: [
    { source: "chat", target: "study_scope", type: "next", condition: null, blocking: null },
    { source: "chat", target: "diagnosis", type: "spawn", condition: null, blocking: true },
    { source: "chat", target: "bundle_review", type: "spawn", condition: null, blocking: true },
    { source: "chat", target: "watch", type: "spawn", condition: null, blocking: false },
    { source: "study_bundle", target: "study_results", type: "next", condition: "run_settled", blocking: null },
    { source: "study_bundle", target: "chat", type: "next", condition: null, blocking: null },
    { source: "study_bundle", target: "bundle_review", type: "spawn", condition: null, blocking: true },
    { source: "study_bundle", target: "watch", type: "spawn", condition: null, blocking: false },
    { source: "study_change", target: "study_results", type: "next", condition: "run_settled", blocking: null },
    { source: "study_change", target: "chat", type: "next", condition: null, blocking: null },
    { source: "study_change", target: "diagnosis", type: "spawn", condition: null, blocking: true },
    { source: "study_change", target: "watch", type: "spawn", condition: null, blocking: false },
    { source: "study_results", target: "study_change", type: "next", condition: "came_by_change", blocking: null },
    { source: "study_results", target: "study_bundle", type: "next", condition: "came_by_bundle", blocking: null },
    { source: "study_results", target: "chat", type: "next", condition: null, blocking: null },
    { source: "study_results", target: "diagnosis", type: "spawn", condition: null, blocking: true },
    { source: "study_results", target: "watch", type: "spawn", condition: null, blocking: false },
    { source: "study_scope", target: "study_change", type: "next", condition: "change_ready", blocking: null },
    { source: "study_scope", target: "study_bundle", type: "next", condition: "bundle_ready", blocking: null },
    { source: "study_scope", target: "chat", type: "next", condition: null, blocking: null },
    { source: "study_scope", target: "watch", type: "spawn", condition: null, blocking: false },
  ],
}

type Walk = components["schemas"]["SessionWalk"]
type Step = components["schemas"]["WalkStep"]
type Edge = components["schemas"]["StepEdge"]

/** A time of the walk, `second` seconds after it started. */
const walkTime = (second: number) => `2026-01-01T08:00:${String(second).padStart(2, "0")}Z`

function walkStep(
  seq: number,
  node_id: string,
  branch_id: string,
  via: Step["via"],
  from: [string, string] | null,
  [opened, closed]: [number, number | null],
  rest: Partial<Step> = {},
): Step {
  return {
    id: `s${seq}`,
    seq,
    node_id,
    branch_id,
    via,
    entered_from: from?.[0] ?? null,
    entered_from_node: from?.[1] ?? null,
    status: closed === null ? "active" : "closed",
    opened_at: walkTime(opened),
    closed_at: closed === null ? null : walkTime(closed),
    turns: [],
    trace: null,
    facts: {},
    outcome: null,
    payload: null,
    edges: [],
    ...rest,
  }
}

function walkEdge(target: string, type: Edge["type"], state: Edge["state"], rest: Partial<Edge> = {}): Edge {
  const blocking = type === "spawn" ? target !== "watch" : null
  return { target, type, state, blocking, condition: null, steps: [], fact: null, value: null, ...rest }
}

/** The scripted session of `tests/fixtures/session_walk_content.json`, without payloads. */
export const SESSION_WALK: Walk = {
  session_id: "s1",
  missing: null,
  definition_hash: GRAPH_DEFINITION.hash,
  definition_held: true,
  current_step_id: "s9",
  branches: [
    { id: "main", node_id: "chat", blocking: null, spawned_from: null, open: true, outcome: null, report_to: null },
    { id: "b1", node_id: "diagnosis", blocking: true, spawned_from: "s1", open: false, outcome: "done", report_to: "s1" },
    { id: "b2", node_id: "watch", blocking: false, spawned_from: "s1", open: false, outcome: "done", report_to: "s4" },
    { id: "b3", node_id: "bundle_review", blocking: true, spawned_from: "s5", open: false, outcome: "done", report_to: "s5" },
    { id: "b4", node_id: "watch", blocking: false, spawned_from: "s5", open: true, outcome: null, report_to: null },
  ],
  steps: [
    walkStep(1, "chat", "main", "start", null, [0, 7], {
      edges: [
        walkEdge("study_scope", "next", "taken", { steps: ["s4"] }),
        walkEdge("diagnosis", "spawn", "taken", { steps: ["s2"] }),
        walkEdge("bundle_review", "spawn", "open"),
        walkEdge("watch", "spawn", "taken", { steps: ["s3"] }),
      ],
    }),
    walkStep(2, "diagnosis", "b1", "spawn", ["s1", "chat"], [1, 2], { outcome: "done" }),
    walkStep(3, "watch", "b2", "spawn", ["s1", "chat"], [3, 11], { outcome: "done" }),
    walkStep(4, "study_scope", "main", "next", ["s1", "chat"], [7, 13], {
      facts: { exec_available: true, specs_ready: true, study_controls: true },
    }),
    walkStep(5, "study_bundle", "main", "next", ["s4", "study_scope"], [13, 19], {
      facts: { run_settled: false },
      edges: [
        walkEdge("study_results", "next", "closed", { condition: "run_settled", fact: "run_settled", value: false }),
        walkEdge("chat", "next", "taken", { steps: ["s8"] }),
        walkEdge("bundle_review", "spawn", "taken", { steps: ["s6"] }),
        walkEdge("watch", "spawn", "taken", { steps: ["s7"] }),
      ],
    }),
    walkStep(6, "bundle_review", "b3", "spawn", ["s5", "study_bundle"], [15, 16], { outcome: "done" }),
    walkStep(7, "watch", "b4", "spawn", ["s5", "study_bundle"], [17, null], { status: "waiting" }),
    walkStep(8, "chat", "main", "next", ["s5", "study_bundle"], [19, 21]),
    walkStep(9, "study_scope", "main", "next", ["s8", "chat"], [21, null], {
      facts: { exec_available: true, specs_ready: false, study_controls: true },
      edges: [
        walkEdge("study_change", "next", "unknown", { condition: "change_ready" }),
        walkEdge("study_bundle", "next", "unknown", { condition: "bundle_ready" }),
        walkEdge("chat", "next", "open"),
        walkEdge("watch", "spawn", "open"),
      ],
    }),
  ],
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
