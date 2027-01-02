/** A table definition drawn fresh by the server. */
import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query"
import { api, unwrapSchema } from "../client"
import type { TableDefinition, TableRenderResponse } from "../types"
import { isConverting, refusalPollMs, useConversionWait } from "./networks"
import { gated, type ReadOptions } from "./shared"

export const tableKeys = {
  /** One definition's render, keyed on the request body as sent. */
  render: (projectId: string, definition: TableDefinition | null) =>
    ["table-render", projectId, definition] as const,
}

const tableRenderQuery = (projectId: string, definition: TableDefinition | null) =>
  queryOptions({
    queryKey: tableKeys.render(projectId, definition),
    queryFn: async ({ signal }): Promise<TableRenderResponse> =>
      unwrapSchema<TableRenderResponse>(
        await api.POST("/api/v1/tables/render", {
          signal,
          body: { project_id: projectId, definition: definition! },
        }),
      ),
    enabled: !!projectId && !!definition,
  })

/** The render with its network column by name, or by record path where two networks share a name. */
function withNetworkNames(table: TableRenderResponse): TableRenderResponse {
  const at = table.columns.findIndex((column) => column.name === "network")
  if (at < 0 || table.networks.length === 0) return table
  const networks = table.networks.map(({ id, name }) => {
    const shared = table.networks.some((other) => other.id !== id && other.name === name)
    return { id, name: shared ? id : name }
  })
  const names = new Map(networks.map(({ id, name }) => [id, name]))
  return {
    ...table,
    networks,
    rows: table.rows.map((row) =>
      row.map((value, i) =>
        i === at && typeof value === "string" ? (names.get(value) ?? value) : value,
      ),
    ),
  }
}

export function useTableRender(
  projectId: string,
  definition: TableDefinition | null,
  opts?: ReadOptions,
) {
  const qc = useQueryClient()
  const query = tableRenderQuery(projectId, definition)
  const render = useQuery({
    ...query,
    select: withNetworkNames,
    // Placeholder only within one project.
    placeholderData: (previous, previousQuery) =>
      previousQuery?.queryKey[1] === projectId ? previous : undefined,
    refetchInterval: (q) => refusalPollMs(qc, projectId, q.state.error),
    ...gated(query, opts),
  })
  useConversionWait(projectId, isConverting(render.error))
  return render
}
