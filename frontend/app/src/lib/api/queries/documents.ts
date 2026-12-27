/**
 * Documents (reports and maps): the project's document routes and the version-number token
 * every save carries.
 */
import {
  queryOptions,
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query"
import { citesAddress } from "@/lib/directive"
import { api, unwrapSchema, unwrapVoid } from "../client"
import { isNotFound } from "../errors"
import type {
  ChartDefinition,
  DocumentCreate,
  DocumentKind,
  DocumentListItem,
  DocumentResponse,
  DocumentSave,
  DocumentUse,
  DocumentVersion,
  MapDocument,
  ReportDocument,
} from "../types"
import { boardKeys } from "./boards"
import { chartKeys, markListed, rereadPinned } from "./charts"
import { projectKeys } from "./projects"
import { gated, showApiError, toast, type ReadOptions } from "./shared"

/** A save refused because a newer version exists. Carries the document as it is now. */
export class DocumentConflictError extends Error {
  current?: DocumentResponse

  constructor(current?: DocumentResponse) {
    super("This document changed since you opened it.")
    this.name = "DocumentConflictError"
    this.current = current
  }
}

export const documentKeys = {
  lists: () => ["documents"] as const,
  list: (projectId: string | undefined, kind: DocumentKind) =>
    ["documents", projectId, kind] as const,
  details: () => ["document"] as const,
  detail: (id: string | undefined) => ["document", id] as const,
  /** Under `detail`, so a delete resets it too. */
  pinned: (id: string | undefined, version: number) => ["document", id, version] as const,
  versions: (id: string | undefined) => ["documents", "versions", id] as const,
  uses: (projectId: string, address: string, sessionId: string | undefined) =>
    ["document-uses", projectId, address, sessionId] as const,
}

export const isReportDocument = (doc: DocumentResponse | undefined): doc is ReportDocument =>
  doc?.kind === "report"

export const isMapDocument = (doc: DocumentResponse | undefined): doc is MapDocument =>
  doc?.kind === "map"

/** The newer of two version numbers, a tie gives `b`. */
export const newerToken = (a: number | undefined, b: number): number =>
  a !== undefined && a > b ? a : b

const KIND_LABEL: Record<DocumentKind, string> = {
  report: "Report",
  map: "Map",
  chart: "Chart",
  table: "Table",
}

const listQuery = (projectId: string | undefined, kind: DocumentKind) =>
  queryOptions({
    queryKey: documentKeys.list(projectId, kind),
    queryFn: async ({ signal }) =>
      unwrapSchema<DocumentListItem[]>(
        await api.GET("/api/v1/projects/{project_id}/documents", {
          signal,
          params: { path: { project_id: projectId! }, query: { kind } },
        }),
      ),
    enabled: !!projectId,
  })

/** Every document of a kind in a project, newest first. */
export function useDocuments(
  projectId: string | undefined,
  kind: DocumentKind,
  opts?: ReadOptions,
) {
  const query = listQuery(projectId, kind)
  return useQuery({ ...query, ...gated(query, opts) })
}

const documentQuery = (projectId: string | undefined, id: string | undefined, version?: number) =>
  queryOptions({
    queryKey: documentKeys.detail(id),
    ...(version !== undefined && { queryKey: documentKeys.pinned(id, version) }),
    queryFn: async ({ signal }): Promise<DocumentResponse> =>
      unwrapSchema<DocumentResponse>(
        await api.GET("/api/v1/projects/{project_id}/documents/{document_id}", {
          signal,
          params: { path: { project_id: projectId!, document_id: id! }, query: { version } },
        }),
      ),
    enabled: !!projectId && !!id,
    // Not `static`, which a delete's reset would skip, though a version never changes.
    staleTime: version === undefined ? 60_000 : Infinity,
  })

/** The newest version of a document. */
export function useDocument(
  projectId: string | undefined,
  id: string | undefined,
  opts?: ReadOptions,
) {
  const query = documentQuery(projectId, id)
  return useQuery({ ...query, ...gated(query, opts) })
}

/** The document `address` (`<kind>:<id>[@<n>]`) names, at its pinned version or else the current one. */
export function useDocumentAt(projectId: string, address: string) {
  const [, id, pin] = /^[a-z]+:([^@#]+)(?:@(\d+))?$/.exec(address) ?? []
  return useQuery({
    ...documentQuery(projectId, id, pin ? Number(pin) : undefined),
    throwOnError: false,
  })
}

/** The ids in `ids` whose document is gone. */
export function useUnavailableDocumentIds(
  projectId: string | undefined,
  ids: string[],
  opts?: ReadOptions,
): string[] {
  return useQueries({
    queries: ids.map((id) => {
      const query = documentQuery(projectId, id)
      return { ...query, ...gated(query, opts) }
    }),
    combine: (results) => ids.filter((_, i) => isNotFound(results[i].error)),
  })
}

const versionsQuery = (projectId: string | undefined, id: string | undefined) =>
  queryOptions({
    queryKey: documentKeys.versions(id),
    queryFn: async ({ signal }) =>
      unwrapSchema<DocumentVersion[]>(
        await api.GET("/api/v1/projects/{project_id}/documents/{document_id}/versions", {
          signal,
          params: { path: { project_id: projectId!, document_id: id! } },
        }),
      ),
    enabled: !!projectId && !!id,
  })

/** The versions of a document, newest first. */
export function useDocumentVersions(
  projectId: string | undefined,
  id: string | undefined,
  opts?: ReadOptions,
) {
  const query = versionsQuery(projectId, id)
  return useQuery({ ...query, ...gated(query, opts) })
}

/** The places that show the chart at an address, leaving out the chat `sessionId`. */
export function useUses(
  projectId: string,
  address: string,
  { sessionId, enabled }: { sessionId?: string; enabled: boolean },
) {
  return useQuery({
    queryKey: documentKeys.uses(projectId, address, sessionId),
    queryFn: async ({ signal }) =>
      unwrapSchema<DocumentUse[]>(
        await api.GET("/api/v1/projects/{project_id}/uses", {
          signal,
          params: {
            path: { project_id: projectId },
            query: { address, session_id: sessionId },
          },
        }),
      ),
    enabled,
    throwOnError: false,
  })
}

/** Cache `doc` as its detail unless a newer version is already cached. */
function cacheIfNewer(qc: QueryClient, doc: DocumentResponse): void {
  const cached = qc.getQueryData<DocumentResponse>(documentKeys.detail(doc.id))
  if (!cached || newerToken(cached.version.number, doc.version.number) === doc.version.number)
    qc.setQueryData(documentKeys.detail(doc.id), doc)
}

function refreshLists(qc: QueryClient, doc: DocumentResponse) {
  // The version histories sit under this root too.
  qc.invalidateQueries({ queryKey: documentKeys.lists() })
  // The sidebar lists reports and maps from the project's contents.
  qc.invalidateQueries({ queryKey: projectKeys.contents(doc.project_id) })
  // A report that cites a chart lists it.
  if (doc.kind === "report") {
    const { markdown } = doc.body
    rereadPinned(
      qc,
      (chart) => !chart.listed && !!chart.document_id && markdown.includes(chart.document_id),
    )
    // The same goes for a table, whose `listed` is on its document read.
    void qc.invalidateQueries({
      queryKey: documentKeys.details(),
      predicate: (q) => {
        const cited = q.state.data as DocumentResponse | undefined
        return cited?.kind === "table" && !cited.listed && markdown.includes(cited.id)
      },
    })
  }
  // Board figures and cited charts draw from their chart document.
  if (doc.kind === "chart") {
    qc.invalidateQueries({ queryKey: boardKeys.all(doc.project_id) })
    qc.invalidateQueries({ queryKey: chartKeys.latest() })
  }
}

/** Cache a write's answer over any read that started before it. */
async function cacheWritten(qc: QueryClient, doc: DocumentResponse): Promise<void> {
  // A rename adds no version, so a read from before it would pass for a newer copy.
  await qc.cancelQueries({ queryKey: documentKeys.detail(doc.id), exact: true })
  // A pinned read carries the document's name and `listed`, which a write can change.
  void qc.invalidateQueries({
    queryKey: documentKeys.detail(doc.id),
    predicate: (q) => q.queryKey.length > 2,
  })
  cacheIfNewer(qc, doc)
  refreshLists(qc, doc)
}

/** PUT a save, throwing `DocumentConflictError` on a 409 with the current document attached. */
async function putRaw(
  projectId: string,
  id: string,
  body: DocumentSave,
): Promise<DocumentResponse> {
  const result = await api.PUT("/api/v1/projects/{project_id}/documents/{document_id}", {
    params: { path: { project_id: projectId, document_id: id } },
    body,
  })
  if (result.response.status === 409) {
    throw new DocumentConflictError(
      (result.error as { document?: DocumentResponse } | undefined)?.document,
    )
  }
  return unwrapSchema<DocumentResponse>(result)
}

/** Shows no error itself, since the caller tells a 409 from a real failure. */
export function useSaveDocument() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ projectId, id, body }: { projectId: string; id: string; body: DocumentSave }) =>
      putRaw(projectId, id, body),
    onSuccess: (doc) => cacheWritten(qc, doc),
    onError: (error) => {
      // The version histories sit under this root, and a conflict means there is a newer one.
      if (error instanceof DocumentConflictError)
        qc.invalidateQueries({ queryKey: documentKeys.lists() })
    },
  })
}

/** Save with the caller's base version. `live` is false for a discarded draft, so its 409 copy is not cached. */
export async function putDocument(
  qc: QueryClient,
  projectId: string,
  id: string,
  body: DocumentSave,
  live: () => boolean = () => true,
): Promise<DocumentResponse> {
  try {
    const doc = await putRaw(projectId, id, body)
    await cacheWritten(qc, doc)
    return doc
  } catch (error) {
    if (error instanceof DocumentConflictError) {
      // A reopen must not rebuild from an older token.
      if (error.current && live()) cacheIfNewer(qc, error.current)
      qc.invalidateQueries({ queryKey: documentKeys.lists() })
    }
    throw error
  }
}

/** Rename a map that has no open draft, from the version `token` the caller saw. */
export async function renameMapById(
  qc: QueryClient,
  projectId: string,
  id: string,
  name: string,
  token: number,
): Promise<void> {
  const cached = qc.getQueryData<DocumentResponse>(documentKeys.detail(id))
  await putDocument(qc, projectId, id, {
    kind: "map",
    version: newerToken(cached?.version.number, token),
    name,
    autosave: false,
  })
}

/** Restore a version: appends a new version with its body. */
export function useRestoreDocument() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({
      projectId,
      id,
      number,
    }: {
      projectId: string
      id: string
      number: number
    }) =>
      unwrapSchema<DocumentResponse>(
        await api.POST(
          "/api/v1/projects/{project_id}/documents/{document_id}/versions/{number}/restore",
          {
            params: {
              path: { project_id: projectId, document_id: id, number },
            },
          },
        ),
      ),
    onSuccess: async (doc, { number }) => {
      await cacheWritten(qc, doc)
      toast.success(`Restored version ${number}`)
    },
    onError: showApiError,
  })
}

export function useDeleteDocument() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ projectId, id }: { projectId: string; id: string; kind: DocumentKind }) =>
      unwrapVoid(
        await api.DELETE("/api/v1/projects/{project_id}/documents/{document_id}", {
          params: { path: { project_id: projectId, document_id: id } },
        }),
      ),
    onSuccess: (_data, { projectId, id, kind }) => {
      toast.success(`${KIND_LABEL[kind]} deleted`)
      // Reset, not remove: a mounted pane refetches and meets the 404.
      qc.resetQueries({ queryKey: documentKeys.detail(id) })
      qc.invalidateQueries({ queryKey: documentKeys.lists() })
      if (kind === "chart") {
        qc.invalidateQueries({ queryKey: boardKeys.all(projectId) })
        qc.invalidateQueries({ queryKey: chartKeys.latest() })
        rereadPinned(qc, (chart) => chart.document_id === id)
      }
      qc.invalidateQueries({ queryKey: projectKeys.contents(projectId) })
    },
    onError: showApiError,
  })
}

/** List a document a chat made, so it stays when the chat is deleted. */
export function useKeepDocument(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrapSchema<DocumentResponse>(
        await api.POST("/api/v1/projects/{project_id}/documents/{document_id}/keep", {
          params: { path: { project_id: projectId, document_id: id } },
        }),
      ),
    onSuccess: async (doc) => {
      markListed(qc, doc.id)
      await cacheWritten(qc, doc)
    },
    onError: showApiError,
  })
}

/** Create a document and return it, once the project's contents know it. Imperative, since the palette has no hook. */
export async function createDocument(
  qc: QueryClient,
  projectId: string,
  body: DocumentCreate,
): Promise<DocumentResponse> {
  const doc = unwrapSchema<DocumentResponse>(
    await api.POST("/api/v1/projects/{project_id}/documents", {
      params: { path: { project_id: projectId } },
      body,
    }),
  )
  qc.setQueryData(documentKeys.detail(doc.id), doc)
  void qc.invalidateQueries({ queryKey: documentKeys.lists() })
  await qc.invalidateQueries({ queryKey: projectKeys.contents(projectId) })
  return doc
}

/** Create the chart document of an inline definition, which the server names if untitled. */
export function useCreateChart(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (chart: {
      definition: ChartDefinition
      title?: string | null
      caption?: string | null
    }) =>
      createDocument(qc, projectId, {
        kind: "chart",
        name: chart.title?.trim().slice(0, 255) || undefined,
        body: { definition: chart.definition, caption: chart.caption ?? null },
      }),
  })
}

/** Create an empty report, toasting the outcome, and return undefined on failure. */
export async function createProjectReport(
  qc: QueryClient,
  projectId: string,
  name = "New report",
): Promise<ReportDocument | undefined> {
  try {
    const doc = await createDocument(qc, projectId, { kind: "report", name })
    toast.success("Report created")
    return doc as ReportDocument
  } catch (error) {
    showApiError(error)
    return undefined
  }
}

/** Copy a document's newest body into a new one. */
export async function duplicateDocument(
  qc: QueryClient,
  projectId: string,
  id: string,
): Promise<DocumentResponse> {
  const doc = unwrapSchema<DocumentResponse>(
    await api.POST("/api/v1/projects/{project_id}/documents/{document_id}/duplicate", {
      params: { path: { project_id: projectId, document_id: id } },
    }),
  )
  qc.setQueryData(documentKeys.detail(doc.id), doc)
  qc.invalidateQueries({ queryKey: documentKeys.lists() })
  qc.invalidateQueries({ queryKey: projectKeys.contents(projectId) })
  toast.success(`${KIND_LABEL[doc.kind]} duplicated`)
  return doc
}

const BLANK_LINE = /\n[ \t]*\n/

/** The blocks of `text` as blank-line separated, stripped parts, joined so a block run is a substring. */
const normalizeBlocks = (text: string): string =>
  `\n\n${text
    .split(BLANK_LINE)
    .map((p) => p.trim())
    .filter(Boolean)
    .join("\n\n")}\n\n`

/** Whether `block` is a contiguous run of whole blocks of `text`. */
const hasBlock = (text: string, block: string): boolean =>
  normalizeBlocks(text).includes(normalizeBlocks(block))

const APPEND_ATTEMPTS = 3

/**
 * Append `markdown` to a report as a new block unless it has it, saving against a fresh read. A
 * chart's line is had once the report cites `cites`, since saving rewrites the line.
 */
export async function appendToReport(
  qc: QueryClient,
  projectId: string,
  reportId: string,
  markdown: string,
  cites?: string,
): Promise<{ report: ReportDocument; appended: boolean }> {
  for (let attempt = 1; ; attempt++) {
    const read = unwrapSchema<DocumentResponse>(
      await api.GET("/api/v1/projects/{project_id}/documents/{document_id}", {
        params: { path: { project_id: projectId, document_id: reportId } },
      }),
    )
    if (read.kind !== "report") throw new Error("This document is not a report.")
    const stored = read.body.markdown
    const held =
      cites === undefined ? hasBlock(stored, markdown.trim()) : citesAddress(stored, cites)
    if (held) {
      cacheIfNewer(qc, read)
      return { report: read, appended: false }
    }
    const next = stored ? `${stored.replace(/\n+$/, "")}\n\n${markdown}` : markdown
    try {
      const saved = await putRaw(projectId, reportId, {
        kind: "report",
        version: read.version.number,
        body: { markdown: next },
        autosave: false,
      })
      await cacheWritten(qc, saved)
      return { report: saved as ReportDocument, appended: true }
    } catch (error) {
      if (!(error instanceof DocumentConflictError) || attempt >= APPEND_ATTEMPTS) throw error
    }
  }
}

/** `appendToReport` as a mutation, for a menu that toasts the outcome. */
export function useAppendToReport(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (to: { reportId: string; markdown: string; cites?: string }) =>
      appendToReport(qc, projectId, to.reportId, to.markdown, to.cites),
  })
}
