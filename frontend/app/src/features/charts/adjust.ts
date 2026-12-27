/** What an Adjust targets, and the chat message the assistant's prompts teach. */
import type { ResolvedChart } from "@/lib/api/types"

export interface AdjustTarget {
  /** Chart if unset. */
  kind?: "chart" | "table"
  /** The address the item is changed by. */
  address: string
  /** The address of the place asking, absent where there is none to change alone. */
  place?: string
  title: string
  /** Set by `isOlderPin`: the server refuses to change this one everywhere. */
  older?: boolean
}

/** Whether `chart` is a listed chart pinned below its `newest` version. */
export const isOlderPin = (chart: ResolvedChart | undefined, newest: number | null | undefined) =>
  !!chart?.listed && chart.version != null && newest != null && chart.version < newest

export type AdjustScope = "everywhere" | "here"

export function adjustMessage(target: AdjustTarget, text: string, scope: AdjustScope): string {
  const only = scope === "here" ? `, scope ${target.place}` : ""
  const kind = target.kind ?? "chart"
  return `Adjust the ${kind} "${target.title}" (${kind} ${target.address}${only}): ${text}`
}
