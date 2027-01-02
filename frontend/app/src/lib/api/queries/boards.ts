/** A scope's board: the figures placed on it, read, and entries removed or restored. */
import {
  keepPreviousData,
  queryOptions,
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { api, unwrapSchema } from "../client"
import type { Board, ScopeKind } from "../types"
import {
  isConverting,
  refusalPollMs,
  useConversionWait,
  useProjectNetworks,
  useRecordVersion,
} from "./networks"
import { gated, showApiError, type ReadOptions } from "./shared"

export const boardKeys = {
  all: (projectId: string) => ["boards", projectId],
  /** Prefix covering every version of one scope's board, for mutations to write through. */
  scope: (projectId: string, kind: ScopeKind, scopeId: string) => [
    "boards",
    projectId,
    kind,
    scopeId,
  ],
  board: (projectId: string, kind: ScopeKind, scopeId: string, version: string | null) => [
    ...boardKeys.scope(projectId, kind, scopeId),
    version,
  ],
}

const boardQuery = (
  projectId: string,
  kind: ScopeKind,
  scopeId: string,
  version: string | null,
  /** Read without asking for the conversion of a comparison's networks, under a key of its own. */
  peek = false,
) =>
  queryOptions({
    queryKey: boardKeys.board(projectId, kind, scopeId, peek ? "peek" : version),
    // The client turns focus refetching off, but a board is where new figures show up.
    refetchOnWindowFocus: true,
    queryFn: async ({ signal, client }) => {
      const board = unwrapSchema<Board>(
        await api.GET("/api/v1/projects/{project_id}/boards/{scope_kind}", {
          signal,
          params: {
            path: { project_id: projectId, scope_kind: kind },
            query: { scope_id: scopeId, ...(peek ? { peek } : {}) },
          },
        }),
      )
      // The watcher reads the peek, so it learns here which figures the open section shows.
      if (kind === "compare" && !peek)
        client.setQueryData(boardKeys.board(projectId, kind, scopeId, "peek"), board)
      return board
    },
  })

/** Only a results board reads the listing for its version, inputs and compare boards take theirs from the board response. */
export function useBoard(
  projectId: string,
  kind: ScopeKind,
  scopeId: string,
  opts?: ReadOptions & { refetchInterval?: number | false },
) {
  const { refetchInterval, ...read } = opts ?? {}
  const { ready, version } = useRecordVersion(
    kind === "results" ? projectId : undefined,
    scopeId,
    read,
  )
  const qc = useQueryClient()
  const query = boardQuery(projectId, kind, scopeId, kind === "results" ? version : null)
  const board = useQuery({
    ...query,
    placeholderData: keepPreviousData,
    refetchInterval: (q) => refusalPollMs(qc, projectId, q.state.error) || refetchInterval,
    ...gated(query, read, kind === "results" ? ready : true),
  })
  useConversionWait(projectId, isConverting(board.error))
  return board
}

/**
 * Several boards of one project in one call, in the order of `views`. They are read in the
 * background, so a comparison is peeked at and the others share `useBoard`'s cache keys.
 */
export function useBoards(
  projectId: string,
  views: readonly ({ kind: ScopeKind; id: string } | null)[],
) {
  const listing = useProjectNetworks(projectId, {
    throwOnError: false,
    enabled: views.some((v) => v?.kind === "results"),
  })
  return useQueries({
    queries: views.map((view) => {
      if (!view)
        return {
          ...boardQuery(projectId, "results", "", null),
          enabled: false,
        }
      const { kind, id: scopeId } = view
      const version =
        kind === "results"
          ? (listing.data?.data.find((n) => n.path === scopeId)?.version ?? null)
          : null
      const query = boardQuery(projectId, kind, scopeId, version, kind === "compare")
      return {
        ...query,
        ...gated(query, { throwOnError: false }, kind === "results" ? listing.isSuccess : true),
      }
    }),
  })
}

/** Remove one entry. The returned board replaces the cached one. */
export function useRemoveBoardEntry(projectId: string, kind: ScopeKind, scopeId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (entryId: string) =>
      unwrapSchema<Board>(
        await api.DELETE("/api/v1/projects/{project_id}/boards/{scope_kind}/entries/{entry_id}", {
          params: {
            path: { project_id: projectId, scope_kind: kind, entry_id: entryId },
            query: { scope_id: scopeId },
          },
        }),
      ),
    onSuccess: (board: Board) =>
      qc.setQueriesData({ queryKey: boardKeys.scope(projectId, kind, scopeId) }, board),
    onError: showApiError,
  })
}

/** Restore a removed entry by its slug. The returned board replaces the cached one. */
export function useRestoreBoardEntry(projectId: string, kind: ScopeKind, scopeId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (slug: string) =>
      unwrapSchema<Board>(
        await api.POST("/api/v1/projects/{project_id}/boards/{scope_kind}/restore", {
          params: {
            path: { project_id: projectId, scope_kind: kind },
            query: { scope_id: scopeId, slug },
          },
        }),
      ),
    onSuccess: (board: Board) =>
      qc.setQueriesData({ queryKey: boardKeys.scope(projectId, kind, scopeId) }, board),
    onError: showApiError,
  })
}
