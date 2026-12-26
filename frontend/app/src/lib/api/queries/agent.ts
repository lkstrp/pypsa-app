/**
 * The assistant's sessions and messages.
 */
import {
  CancelledError,
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
  type QueryFunctionContext,
  type UseQueryResult,
} from "@tanstack/react-query"
import { useEffect, useRef } from "react"
import { toast } from "sonner"
import { api, unwrap, unwrapSchema, unwrapVoid } from "../client"
import type {
  AgentMessageResponse,
  AgentSessionCreate,
  MessageContext,
  AgentSessionSummary,
  AgentSessionView,
  ChartRefPart,
  LayoutPart,
  ProjectListResponse,
  ProjectResponse,
  QuestionAnswer,
  Resource,
  WireFrame,
} from "../types"
import type { paths } from "../schema"
import { apply, isAfter, merge } from "../session-view"
import { openStream } from "../stream"
import { adminKeys } from "./admin"
import { chartKeys, rereadPinned } from "./charts"
import { boardKeys } from "./boards"
import { networkKeys } from "./networks"
import { projectFilterQ, projectKeys } from "./projects"
import { markAgentEdit } from "@/lib/report-edits"
import { documentKeys } from "./documents"
import { runKeys } from "./runs"
import { gated, showApiError, type ReadOptions } from "./shared"

export const agentKeys = {
  sessions: () => ["agent-sessions"],
  sessionList: (filterQ: string | undefined) => ["agent-sessions", filterQ ?? null],
  // Off the list prefix: the session's stream keeps the view current, so a list
  // invalidation never refetches it.
  session: (id: string | undefined) => ["agent-session", id],
  // The open study's read, refreshed by the `study` touch rather than the stream's snapshot.
  study: (id: string | undefined) => ["agent-session-study", id],
}

export interface ToolEffectContext {
  sessionId: string
  projectId?: string
}

export type QueryKeys = readonly (readonly unknown[])[]

/** The query keys each touched resource stales, given the turn's session and project. */
const resourceStales = {
  runs: () => [runKeys.lists(), adminKeys.runs()],
  session: (ctx) => [agentKeys.session(ctx.sessionId)],
  "project-contents": (ctx) => (ctx.projectId ? [projectKeys.contents(ctx.projectId)] : []),
  workdir: (ctx) =>
    ctx.projectId
      ? [
          projectKeys.workdirRoot(ctx.projectId),
          [...boardKeys.all(ctx.projectId), "inputs"],
          [...boardKeys.all(ctx.projectId), "figure"],
        ]
      : [],
  networks: (ctx) => (ctx.projectId ? [networkKeys.list(ctx.projectId)] : []),
  documents: () => [documentKeys.lists(), documentKeys.details(), chartKeys.latest()],
  study: (ctx) => [agentKeys.study(ctx.sessionId)],
  boards: (ctx) => (ctx.projectId ? [boardKeys.all(ctx.projectId), chartKeys.latest()] : []),
} satisfies Record<Resource, (ctx: ToolEffectContext) => QueryKeys>

/** The union of each touched resource's keys, deduplicated by key identity. */
export function effectKeys(touched: readonly Resource[], ctx: ToolEffectContext): QueryKeys {
  const seen = new Set<string>()
  const out: (readonly unknown[])[] = []
  for (const resource of touched) {
    for (const key of resourceStales[resource](ctx)) {
      const id = JSON.stringify(key)
      if (seen.has(id)) continue
      seen.add(id)
      out.push(key)
    }
  }
  return out
}

/** The name of the tool a result answers, from the call's part in the view. */
function calledTool(
  view: AgentSessionView | undefined,
  result: { message_id: string; id: string },
): string | undefined {
  const parts = view?.messages?.find((m) => m.id === result.message_id)?.parts.parts
  return parts?.flatMap((p) => (p.type === "tool-call" && p.id === result.id ? [p.name] : []))[0]
}

/** The session's open study with its newest stored bundle review. */
export function useSessionStudy(sessionId: string) {
  return useQuery({
    queryKey: agentKeys.study(sessionId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/agent/sessions/{session_id}/study", {
          params: { path: { session_id: sessionId } },
          signal,
        }),
      ),
    // A missing read leaves the mark off rather than failing the chat pane.
    throwOnError: false,
  })
}

/** The session list, optionally narrowed by a filter AST (the project facet). */
const agentSessionsQuery = (filterQ?: string) =>
  queryOptions({
    queryKey: agentKeys.sessionList(filterQ),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/agent/sessions/", {
          signal,
          params: { query: { filter_q: filterQ } },
        }),
      ),
    staleTime: 5000,
    // Only the open chat streams, so a reply running elsewhere settles by polling.
    refetchInterval: (query) => (query.state.data?.some((s) => s.running) ? 5000 : false),
  })

export function useAgentSessions(filterQ?: string, opts?: ReadOptions) {
  const query = agentSessionsQuery(filterQ)
  return useQuery({ ...query, ...gated(query, opts) })
}

/** How long stream frames coalesce before one cache write, so a streaming reply does not re-render per delta. */
export const FLUSH_MS = 100

const FRAME_NAMES = [
  "message",
  "text-delta",
  "part",
  "tool-result",
  "session",
  "project",
  "monitors",
] as const satisfies readonly WireFrame["event"][]

/** A frame with the log id the wire stamped it with (`MessageEvent.lastEventId`). */
interface StampedFrame {
  id: string
  frame: WireFrame
}

const isOpen = (m: AgentMessageResponse) => m.status === "queued" || m.status === "streaming"

const hasOpenReply = (view: AgentSessionView | undefined) =>
  !!view?.messages?.some((m) => m.role === "assistant" && isOpen(m))

/** The last layout part of a message, which is cumulative over the turn's steps. */
function lastLayout(message: AgentMessageResponse): LayoutPart | null {
  const parts = message.parts.parts ?? []
  for (let index = parts.length - 1; index >= 0; index--) {
    const part = parts[index]
    if (part.type === "layout") return part
  }
  return null
}

/** The view query's options, which the open's fetch must reuse or `fetchQuery` drops `merge`. */
export function sessionViewQuery(sessionId: string | undefined) {
  return {
    queryKey: agentKeys.session(sessionId),
    queryFn: async ({ signal }: QueryFunctionContext) =>
      unwrapSchema<AgentSessionView>(
        await api.GET("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: sessionId! } },
          signal,
        }),
      ),
    // TanStack types the sharing callback over `unknown`; this query only ever holds a view.
    structuralSharing: (old: unknown, fresh: unknown) =>
      merge(old as AgentSessionView | undefined, fresh as AgentSessionView),
  }
}

/** Whether the server's thread shows a message now, read past the cache, which may be older than it. */
export async function sessionShowsMessage(sessionId: string, messageId: string): Promise<boolean> {
  const view = unwrapSchema<AgentSessionView>(
    await api.GET("/api/v1/agent/sessions/{session_id}", {
      params: { path: { session_id: sessionId } },
    }),
  )
  return !!view.messages?.some((m) => m.id === messageId)
}

/**
 * One session's view, kept current by its stream. Each open buffers frames, fetches a snapshot
 * taken after the log head, then applies the buffer over it. Outside an open, frames coalesce
 * into one write per `FLUSH_MS`.
 */
export function useSessionView(
  sessionId: string | undefined,
  projectId?: string,
  opts?: {
    onChartRef?(part: ChartRefPart): void
    /**
     * A layout part as it arrives: each `layout` part frame, and the last layout part of a
     * `message` frame of an active assistant row that is no longer open. Parts are cumulative
     * and may repeat; the receiver applies only the steps it has not applied.
     */
    onLayoutPart?(messageId: string, part: LayoutPart): void
    /** A live `change-card` part frame: the turn of this message changed something. */
    onTurnChanged?(messageId: string): void
    /** After each open's snapshot syncs, before the buffered frames apply over it. */
    onLayoutSnapshot?(view: AgentSessionView | undefined): void
    /** False for an optional read whose failure must not reach the error boundary. */
    throwOnError?: boolean
  },
): UseQueryResult<AgentSessionView> {
  const qc = useQueryClient()
  // Held in a ref like the project, so a new callback never reopens the stream.
  const onChartRefRef = useRef(opts?.onChartRef)
  onChartRefRef.current = opts?.onChartRef
  const onLayoutPartRef = useRef(opts?.onLayoutPart)
  onLayoutPartRef.current = opts?.onLayoutPart
  const onTurnChangedRef = useRef(opts?.onTurnChanged)
  onTurnChangedRef.current = opts?.onTurnChanged
  const onLayoutSnapshotRef = useRef(opts?.onLayoutSnapshot)
  onLayoutSnapshotRef.current = opts?.onLayoutSnapshot
  // Read inside the stream effect without reopening the stream when the caller's project changes.
  const projectIdRef = useRef(projectId)
  projectIdRef.current = projectId

  const query = useQuery({
    ...sessionViewQuery(sessionId),
    enabled: !!sessionId,
    // Spread only when set: an explicit undefined would mask the client's default.
    ...(opts?.throwOnError !== undefined && {
      throwOnError: opts.throwOnError,
    }),
  })

  useEffect(() => {
    if (!sessionId) return
    const options = sessionViewQuery(sessionId)
    const { queryKey } = options
    let disposed = false
    // Frames held back while an open's snapshot is in flight, and the batch one flush writes.
    let buffer: StampedFrame[] = []
    let batch: StampedFrame[] = []
    let flushTimer: ReturnType<typeof setTimeout> | null = null
    // Opens seen and the latest one whose snapshot landed; frames buffer while they differ.
    let opened = 0
    let synced = 0
    // Not cleared on reopen: a reconnect may redeliver a tool result this client already handled.
    const firedToolIds = new Set<string>()
    const firedChartRefs = new Set<string>()
    const firedDocumentRefs = new Set<string>()

    const deliver = (frames: StampedFrame[]) => {
      if (frames.length === 0) return
      const before = qc.getQueryData<AgentSessionView>(queryKey)
      qc.setQueryData<AgentSessionView>(
        queryKey,
        (view) => view && frames.reduce((acc, { id, frame }) => apply(acc, frame, id), view),
      )
      // Mirrors the reducer, which drops a `message` frame not after the view's `seq`.
      let seq = before?.seq
      for (const { id, frame } of frames) {
        const fresh = seq === undefined || isAfter(id, seq)
        if (fresh) seq = id
        switch (frame.event) {
          case "tool-result":
            if (firedToolIds.has(frame.id)) break
            firedToolIds.add(frame.id)
            for (const key of effectKeys(frame.touched, {
              sessionId,
              projectId: projectIdRef.current,
            }))
              void qc.invalidateQueries({ queryKey: key })
            // Drawing or tabling a chart lists none, but a report or board write can list one already drawn.
            if (
              (frame.touched.includes("documents") || frame.touched.includes("boards")) &&
              !["create_chart", "create_table"].includes(
                calledTool(qc.getQueryData(queryKey), frame) ?? "",
              )
            )
              rereadPinned(qc, (chart) => !chart.listed)
            break
          case "part": {
            const { part } = frame
            const key = `${frame.message_id}:${frame.index}`
            if (part.type === "layout") {
              if (fresh) onLayoutPartRef.current?.(frame.message_id, part)
              break
            }
            if (part.type === "change-card") {
              if (fresh && part.live) onTurnChangedRef.current?.(frame.message_id)
              break
            }
            if (part.type === "document-ref") {
              // Keyed by log id too, since two edits of one document in a turn share message and index.
              const refKey = `${id}:${key}`
              if (firedDocumentRefs.has(refKey)) break
              firedDocumentRefs.add(refKey)
              if (part.kind === "report") markAgentEdit(part.document_id, part.version)
              void qc.invalidateQueries({ queryKey: documentKeys.detail(part.document_id) })
              break
            }
            if (part.type !== "chart-ref" || part.project_id !== projectIdRef.current) break
            if (firedChartRefs.has(key)) break
            firedChartRefs.add(key)
            onChartRefRef.current?.(part)
            break
          }
          case "message": {
            const { message } = frame
            if (!fresh || message.role !== "assistant") break
            const view = qc.getQueryData<AgentSessionView>(queryKey)
            applySessionRunning(qc, sessionId, isOpen(message) || hasOpenReply(view))
            if (isOpen(message) || !message.active) break
            // A row settled before, or new here with versions, is a version switch, not a turn ending.
            const prior = before?.messages?.find((m) => m.id === message.id)
            const finished = prior ? isOpen(prior) : message.version_count == null
            if (!finished) break
            const found = lastLayout(message)
            if (found) onLayoutPartRef.current?.(message.id, found)
            break
          }
          case "session":
            applySessionTitle(qc, sessionId, frame.name)
            break
          case "project":
            applyProjectName(qc, frame.project_id, frame.name)
            break
        }
      }
    }

    const flush = () => {
      if (flushTimer) clearTimeout(flushTimer)
      flushTimer = null
      const frames = batch
      batch = []
      deliver(frames)
    }

    const receive = (stamped: StampedFrame) => {
      if (synced < opened) {
        buffer.push(stamped)
        return
      }
      batch.push(stamped)
      flushTimer ??= setTimeout(flush, FLUSH_MS)
    }

    // The open's snapshot; a cancelled fetch is retried and dedupes onto its replacement.
    const snapshot = (generation: number): Promise<unknown> =>
      qc.fetchQuery(options).catch((error: unknown) => {
        if (!(error instanceof CancelledError) || disposed || generation !== opened) throw error
        return snapshot(generation)
      })

    const onOpen = () => {
      // Frames from before a reconnect do not wait on its snapshot.
      flush()
      const generation = ++opened
      void qc
        .cancelQueries({ queryKey, exact: true })
        .then(() => snapshot(generation))
        .then(
          () => {
            // A later open supersedes this one and applies the buffer after its own snapshot.
            if (disposed || generation !== opened) return
            synced = generation
            handle.markSynced()
            // Runs before the buffer so the ledgers are seeded before the frames over it apply.
            const view = qc.getQueryData<AgentSessionView>(queryKey)
            onLayoutSnapshotRef.current?.(view)
            // A reply opened before the connect sends no `message` frame.
            applySessionRunning(qc, sessionId, hasOpenReply(view))
            const frames = buffer
            buffer = []
            deliver(frames)
          },
          () => {
            // Without a snapshot the buffer must not apply, or the view jumps past a gap the stream never replays.
            if (disposed || generation !== opened) return
            handle.reconnect()
          },
        )
    }

    const onEvent = (name: string, data: string, id: string) => {
      let frame: WireFrame
      try {
        frame = JSON.parse(data) as WireFrame
      } catch (error) {
        console.error(`Dropped a malformed ${name} frame from the session stream.`, error)
        return
      }
      receive({ id, frame })
    }

    const handle = openStream(`/api/v1/agent/sessions/${sessionId}/stream`, {
      events: FRAME_NAMES,
      onOpen,
      onEvent,
    })

    return () => {
      disposed = true
      handle?.close()
      if (flushTimer) clearTimeout(flushTimer)
      buffer = []
      batch = []
    }
  }, [sessionId, qc])

  return query
}

/**
 * Create a session imperatively, for the new-chat composer, which only learns the
 * project id once the project exists.
 */
export async function createAgentSession(
  qc: QueryClient,
  projectId: string,
): Promise<AgentSessionView> {
  const session = unwrapSchema<AgentSessionView>(
    await api.POST("/api/v1/agent/sessions/", {
      body: { project_id: projectId } as AgentSessionCreate, // `name` is required only by the generator; the server defaults it
    }),
  )
  const summary: AgentSessionSummary = {
    id: session.id,
    name: session.name,
    node_models: session.node_models,
    project_id: session.project_id,
    updated_at: session.updated_at,
    running: false,
  }
  qc.setQueryData<AgentSessionSummary[]>(
    agentKeys.sessionList(projectFilterQ(projectId)),
    (old) => old && [summary, ...old],
  )
  void qc.invalidateQueries({ queryKey: agentKeys.sessions() })
  void qc.invalidateQueries({ queryKey: projectKeys.contents(projectId) })
  return session
}

/**
 * Write a just-created session, and the first message when sent, into the view cache so the chat column renders it at once.
 */
export function seedSessionView(
  qc: QueryClient,
  session: AgentSessionView,
  sent?: { messageId: string; content: string },
) {
  const messages: AgentMessageResponse[] = sent
    ? [
        {
          id: sent.messageId,
          role: "user",
          status: "complete",
          active: false,
          parts: { version: 1, parts: [{ type: "text", text: sent.content }] },
          parts_seq: "0",
          created_at: new Date().toISOString(),
        },
      ]
    : []
  qc.setQueryData<AgentSessionView>(agentKeys.session(session.id), { ...session, messages })
}

/** Partial session patch. `name` takes no null, a rename cannot clear it. */
export type AgentSessionPatch = NonNullable<
  paths["/api/v1/agent/sessions/{session_id}"]["patch"]["requestBody"]
>["content"]["application/json"]

export function useUpdateAgentSession(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (patch: AgentSessionPatch) =>
      unwrap(
        await api.PATCH("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: sessionId } },
          body: patch,
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: agentKeys.sessions() })
      qc.invalidateQueries({ queryKey: projectKeys.root() })
    },
    onError: showApiError,
  })
}

export function useDeleteAgentSession() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrapVoid(
        await api.DELETE("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: id } },
        }),
      ),
    onSuccess: (_data, id) => {
      toast.success("Chat deleted")
      qc.removeQueries({ queryKey: agentKeys.session(id) })
      qc.invalidateQueries({ queryKey: agentKeys.sessions() })
      qc.invalidateQueries({ queryKey: projectKeys.root() })
    },
    onError: showApiError,
  })
}

/** One user message with its view context. */
export interface OutgoingMessage {
  content: string
  context: MessageContext
  /** The user's picks on the open question batch; sent only when present. */
  answers?: QuestionAnswer[]
}

// The turn mutations below invalidate nothing, since the session stream announces each change.

/** Post one user message to a session; the reply arrives on the session stream. */
export async function sendAgentMessage(
  sessionId: string,
  { content, context, answers }: OutgoingMessage,
) {
  return unwrap(
    await api.POST("/api/v1/agent/sessions/{session_id}/messages", {
      params: { path: { session_id: sessionId } },
      body: { content, context, ...(answers && { answers }) },
    }),
  )
}

/** Undo the session's last reply. The server reverts what it can and answers what it did. */
export async function undoAgentTurn(sessionId: string, messageId: string) {
  return unwrap(
    await api.POST("/api/v1/agent/sessions/{session_id}/messages/{message_id}/undo", {
      params: { path: { session_id: sessionId, message_id: messageId } },
    }),
  )
}

/** Refetch what an undone turn changed: documents, boards, runs, project contents and the workdir. */
export function invalidateUndoneTurn(qc: QueryClient, ctx: ToolEffectContext) {
  for (const queryKey of effectKeys(
    ["documents", "boards", "runs", "workdir", "project-contents"],
    ctx,
  ))
    void qc.invalidateQueries({ queryKey })
  void qc.invalidateQueries({ queryKey: documentKeys.details() })
  // An undo can also unlist a chart.
  rereadPinned(qc, () => true)
}

export function useSendAgentMessage(sessionId: string) {
  return useMutation({
    mutationFn: (message: OutgoingMessage) => sendAgentMessage(sessionId, message),
    onError: showApiError,
  })
}

export function useRegenerateMessage(sessionId: string) {
  return useMutation({
    mutationFn: async (messageId: string) =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/messages/{message_id}/regenerate", {
          params: { path: { session_id: sessionId, message_id: messageId } },
        }),
      ),
    onError: showApiError,
  })
}

export function useSetActiveVersion(sessionId: string) {
  return useMutation({
    mutationFn: async ({ messageId, index }: { messageId: string; index: number }) =>
      unwrapVoid(
        await api.PUT("/api/v1/agent/sessions/{session_id}/messages/{message_id}/active-version", {
          params: { path: { session_id: sessionId, message_id: messageId } },
          body: { index },
        }),
      ),
    onError: showApiError,
  })
}

export function useCancelAgentSession(sessionId: string) {
  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/cancel", {
          params: { path: { session_id: sessionId } },
        }),
      ),
    onError: showApiError,
  })
}

/**
 * Fold the stream's `session` frame into the session lists without a refetch.
 */
function applySessionTitle(qc: QueryClient, sessionId: string, sessionTitle: string): void {
  if (!sessionTitle) return
  qc.setQueriesData<AgentSessionSummary[]>({ queryKey: agentKeys.sessions() }, (old) =>
    old?.map((s) => (s.id === sessionId ? { ...s, name: sessionTitle } : s)),
  )
}

/** Fold the open chat's reply state into the session lists without a refetch. */
function applySessionRunning(qc: QueryClient, sessionId: string, running: boolean): void {
  qc.setQueriesData<AgentSessionSummary[]>({ queryKey: agentKeys.sessions() }, (old) =>
    old?.map((s) => (s.id === sessionId ? { ...s, running } : s)),
  )
}

/**
 * Fold the turn stream's `project` frame into the caches directly, so the project row and
 * lists (the sidebar switcher and the projects page read the latter) update without a refetch.
 */
function applyProjectName(qc: QueryClient, projectId: string, projectName: string): void {
  if (!projectName || !projectId) return
  qc.setQueryData<ProjectResponse>(projectKeys.detail(projectId), (old) =>
    old ? { ...old, name: projectName, name_is_default: false } : old,
  )
  // The ["projects"] prefix matches every cached list, so the shape is checked before mapping rows.
  qc.setQueriesData<ProjectListResponse>({ queryKey: projectKeys.lists() }, (old) =>
    old && Array.isArray(old.data)
      ? {
          ...old,
          data: old.data.map((p) =>
            p.id === projectId ? { ...p, name: projectName, name_is_default: false } : p,
          ),
        }
      : old,
  )
}
