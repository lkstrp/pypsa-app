import type { ComponentDataResponse } from "@/lib/api/types"

type Attributes = ComponentDataResponse["attributes"]

/** The heading of each group the API names, in the order they are shown. */
export const GROUP_LABELS: Record<Attributes[string]["group"], string> = {
  input: "Inputs",
  result: "Results",
  own: "Own columns",
}

/**
 * The schema types `components_count` as an open bag of `unknown`, so the
 * coercion happens once here instead of every consumer asserting
 * `Record<string, number>` and then not trusting it. Absent counts stay
 * `undefined` — "not loaded yet" is not the same answer as "no components".
 */
export function componentCounts(
  raw: Record<string, unknown> | null | undefined,
): Record<string, number> | undefined {
  if (!raw) return undefined
  return Object.fromEntries(Object.entries(raw).map(([name, n]) => [name, Number(n) || 0]))
}

/** The columns under each group's heading, in the API's column order within a group. */
export function groupColumns(columns: string[], attributes: Attributes): [string, string[]][] {
  return Object.entries(GROUP_LABELS).flatMap(([group, label]): [string, string[]][] => {
    const members = columns.filter((c) => attributes[c]?.group === group)
    return members.length ? [[label, members]] : []
  })
}
