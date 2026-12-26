import type { ChartDefinition, TableDefinition } from "@/lib/api/types"
import { baseName } from "@/lib/file-kind"

/** The groupers a metric's default grouping uses. */
const DEFAULT_GROUPERS = ["carrier", "bus_carrier"]

/** What an item without a caption shows, its networks or file, the grouping and the unit. */
export function gist(
  definition: ChartDefinition | TableDefinition,
  drawn: { networks: string[]; unit?: string | null; columns?: string[] } | null,
): string {
  const file = "files" in definition ? definition.files?.[0] : undefined
  const query = "query" in definition ? definition.query : undefined
  const stated = query && "groupby" in query ? query.groupby : undefined
  // An unset grouping is the metric's default, which only the drawn columns tell.
  const groupby =
    stated ??
    (definition.source === "statistics"
      ? DEFAULT_GROUPERS.filter((name) => drawn?.columns?.includes(name))
      : undefined)
  return [
    file ? baseName(file) : drawn?.networks.join(", "),
    Array.isArray(groupby) && groupby.length > 0 && `by ${groupby.join(", ")}`,
    drawn?.unit,
  ]
    .filter(Boolean)
    .join(", ")
}
