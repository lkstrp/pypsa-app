/**
 * Query-key factories, one per cache-key shape used across lib/api/queries/*.
 * Every hook gets its key from here instead of writing the array inline, so a
 * key's shape is defined exactly once.
 */

export interface SessionFilters {
  source?: string
  outcome?: string
  stage?: string
  signal?: string
  batch?: string
}

export interface InboxFilters {
  kind?: "bug" | "idea" | "other"
  service_name?: string
  trusted?: boolean
  status?: "untriaged" | "filed" | "dismissed"
}

export const keys = {
  sessions: (filters: SessionFilters = {}) => ["sessions", filters],
  reviewQueue: () => ["review"],
  session: (id: string) => ["session", id],
  conversation: (id: string) => ["session", id, "conversation"],
  walk: (id: string) => ["session", id, "walk"],
  /** The prefix of every per-turn read (spans, prompt), so one call refreshes them all. */
  turns: (id: string) => ["session", id, "turns"],
  spans: (id: string, messageId: string) => ["session", id, "turns", messageId, "spans"],
  span: (spanId: string) => ["span", spanId],
  prompt: (id: string, messageId: string) => ["session", id, "turns", messageId, "prompt"],
  promptDiff: (a: string, b: string) => ["prompt-diff", a, b],
  artifacts: (id: string) => ["session", id, "artifacts"],
  runs: (id: string) => ["session", id, "runs"],
  toolsets: (id: string) => ["session", id, "toolsets"],
  toolDefinitions: (hash: string) => ["tool-definitions", hash],
  failureModes: () => ["failure-modes"],
  projects: () => ["projects"],
  models: () => ["models"],
  personas: () => ["personas"],
  schedules: () => ["schedules"],
  overview: () => ["overview"],
  /** Without a limit, the prefix every batch-related key shares. */
  batches: (limit?: number) => (limit === undefined ? ["batches"] : ["batches", "list", limit]),
  batch: (batch: string) => ["batches", "detail", batch],
  batchTrials: (batch: string) => ["batches", "detail", batch, "trials"],
  compare: (batch: string, against: string) => ["batches", "detail", batch, "compare", against],
  case: (key: string) => ["case", key],
  settings: () => ["settings"],
  connections: () => ["settings", "connections"],
  graphVersions: () => ["graph", "definitions"],
  graphDefinition: (hash: string | undefined) => ["graph", "definitions", hash],
  inbox: (filters: InboxFilters = {}) => ["inbox", filters],
  inboxReport: (id: string) => ["inbox", "report", id],
}
