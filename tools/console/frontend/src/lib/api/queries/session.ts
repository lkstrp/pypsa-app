/** The Session page's reads, each a thin `useQuery` over `api` and `unwrap` keyed from `keys.ts`. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrap, type Schemas } from "@/lib/api/client"
import { keys } from "./keys"

export type SessionDetail = Schemas["SessionDetail"]
export type Conversation = Schemas["Conversation"]
export type SessionWalk = Schemas["SessionWalk"]
export type WalkBranch = Schemas["WalkBranch"]
export type WalkStep = Schemas["WalkStep"]
export type ConversationTurn = Schemas["ConversationTurn"]
export type ConversationItem = ConversationTurn["items"][number]
export type ToolCallItem = Schemas["ToolCall"]
export type ToolGroupItem = Schemas["ToolGroup"]
export type AskCardItem = Schemas["AskCard"]
export type LabelIn = Schemas["LabelIn"]
export type ToolsetUse = Schemas["ToolsetUse"]
export type RunRefView = Schemas["RunRefView"]

/** The chat-message shapes the inbox's report snapshot still renders through `MessageList`. */
export interface TextPart {
  type: "text"
  text: string
}

export interface ToolCallPart {
  type: "tool-call"
  id: string
  name: string
  args: Record<string, unknown>
  summary: string
}

export interface RunRefPart {
  type: "run-ref"
  run_id: string
  name: string
}

export interface ChangedFileEntry {
  path: string
  status: string
  additions: number | null
  deletions: number | null
}

export interface ChangeCardPart {
  type: "change-card"
  files: ChangedFileEntry[]
  /** Absent or null on a card that changed no workflow files. */
  parent?: string | null
  commit?: string | null
}

/** A chart a turn drew, which the console names and the app draws. */
export interface ChartPart {
  type: "chart"
  project_id: string
  address: string
  title: string
}

/** A table a turn made, which the console names and the app draws. */
export interface TablePart {
  type: "table"
  project_id: string
  address: string
  title: string
}

/** A board figure a turn placed, resolved through the project's board. */
export interface ChartRefPart {
  type: "chart-ref"
  project_id: string
  address: { surface: string; section?: string | null; item?: string | null }
  title: string
  gist: string | null
}

/** A document the turn wrote to. */
export interface DocumentRefPart {
  type: "document-ref"
  document_id: string
  kind: "report" | "map" | "chart" | "table"
  name: string
}

/** A batch of questions the assistant put to the user. */
export interface AskPart {
  type: "ask"
  questions: Record<string, unknown>[]
}

/** One answered question, on the user's message. */
export interface AnswerPart {
  type: "answer"
  question_id: string
  key: string
  values: string[]
}

/** The app's `MessagePart` discriminated union (`schemas/agent.py`), which the
 * console only ever consumes through the untyped `/messages` passthrough. */
export type MessagePart =
  | TextPart
  | ToolCallPart
  | RunRefPart
  | ChangeCardPart
  | ChartPart
  | ChartRefPart
  | TablePart
  | DocumentRefPart
  | AskPart
  | AnswerPart

export type MessageRole = "user" | "assistant" | "event"
export type MessageStatus = "complete" | "queued" | "streaming" | "error" | "cancelled" | "interrupted"

/** One chat row, folded from the app's `AgentMessageResponse` shape. */
export interface AgentMessage {
  id: string
  role: MessageRole
  status: MessageStatus
  parts: MessagePart[]
  created_at: string
}


export function useSessionDetail(sessionId: string) {
  return useQuery({
    queryKey: keys.session(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}", { params: { path: { session_id: sessionId } } }),
      ),
  })
}

/** The session's turns with their items, the page's timeline and conversation. */
export function useConversation(sessionId: string) {
  return useQuery({
    queryKey: keys.conversation(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/conversation", {
          params: { path: { session_id: sessionId } },
        }),
      ),
  })
}

/** The session's walk, polled while its definition is not held, as that fetch finishes later. */
export function useWalk(sessionId: string) {
  return useQuery({
    queryKey: keys.walk(sessionId),
    queryFn: async () =>
      unwrap(await api.GET("/api/sessions/{session_id}/walk", { params: { path: { session_id: sessionId } } })),
    refetchInterval: ({ state: { data } }) => (data?.definition_hash && !data.definition_held ? 5000 : false),
  })
}

/** A turn's span tree, disabled until a `messageId` is selected. */
export function useSpans(sessionId: string, messageId: string | undefined) {
  return useQuery({
    queryKey: keys.spans(sessionId, messageId ?? ""),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/turns/{message_id}/spans", {
          params: { path: { session_id: sessionId, message_id: messageId ?? "" } },
        }),
      ),
    enabled: messageId !== undefined,
  })
}

/** One span's full detail, disabled until a `spanId` is selected. */
export function useSpanDetail(spanId: string | undefined) {
  return useQuery({
    queryKey: keys.span(spanId ?? ""),
    queryFn: async () =>
      unwrap(await api.GET("/api/spans/{span_id}", { params: { path: { span_id: spanId ?? "" } } })),
    enabled: spanId !== undefined,
  })
}

/** The session's bundle YAML, `null` until one was written. */
export function useArtifacts(sessionId: string) {
  return useQuery({
    queryKey: keys.artifacts(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/artifacts", {
          params: { path: { session_id: sessionId } },
        }),
      ),
  })
}

/** A turn's reconstructed first model request, disabled until a `messageId` is selected. */
export function usePrompt(sessionId: string, messageId: string | undefined) {
  return useQuery({
    queryKey: keys.prompt(sessionId, messageId ?? ""),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/turns/{message_id}/prompt", {
          params: { path: { session_id: sessionId, message_id: messageId ?? "" } },
        }),
      ),
    enabled: messageId !== undefined,
  })
}

/** The unified diff between the two `"{sessionId}/{messageId}"` refs `a` and
 * `b`, disabled until both are picked. */
export function usePromptDiff(a: string | undefined, b: string | undefined) {
  return useQuery({
    queryKey: keys.promptDiff(a ?? "", b ?? ""),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/prompt-diff", {
          params: { query: { a: a ?? "", b: b ?? "" } },
        }),
      ),
    enabled: a !== undefined && b !== undefined,
  })
}

/** Every run the session's turns started, with the turn each belongs to. */
export function useRuns(sessionId: string) {
  return useQuery({
    queryKey: keys.runs(sessionId),
    queryFn: async () =>
      unwrap(await api.GET("/api/sessions/{session_id}/runs", { params: { path: { session_id: sessionId } } })),
  })
}

/** The tool set each model call carried, with whether it changed from the call before. */
export function useToolsets(sessionId: string) {
  return useQuery({
    queryKey: keys.toolsets(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/toolsets", {
          params: { path: { session_id: sessionId } },
        }),
      ),
  })
}

/** One tool set's definitions by content hash, disabled until a hash is given. */
export function useToolDefinitions(hash: string | null | undefined) {
  return useQuery({
    queryKey: keys.toolDefinitions(hash ?? ""),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/tool-definitions/{digest}", { params: { path: { digest: hash ?? "" } } }),
      ),
    enabled: Boolean(hash),
  })
}

/** The failure modes a reviewer can tag a session with. */
export function useFailureModes() {
  return useQuery({
    queryKey: keys.failureModes(),
    queryFn: async () => unwrap(await api.GET("/api/failure-modes")),
  })
}

/** Saves the review label, then refreshes the session and this week's queue. */
export function useSaveLabel(sessionId: string) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (body: LabelIn) =>
      unwrap(
        await api.PUT("/api/sessions/{session_id}/label", {
          params: { path: { session_id: sessionId } },
          body,
        }),
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: keys.session(sessionId), exact: true })
      queryClient.invalidateQueries({ queryKey: keys.reviewQueue() })
    },
  })
}
