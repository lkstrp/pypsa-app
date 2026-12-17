import { ApiError } from "@/lib/api/client"

/** ISO timestamp as `YYYY-MM-DD HH:MM:SS` (UTC), without fractional seconds. */
export function formatTimestamp(value: string | null | undefined): string {
  if (!value) return "–"
  return value.replace("T", " ").replace(/(\.\d+)?(Z|[+-]00:00)?$/, "")
}

/** The API's message for an `ApiError`, a generic line for anything else. */
export function errorText(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong."
}

/** A fraction as a whole-number percentage, "–" when absent. */
export function formatPercent(value: number | null | undefined): string {
  return value == null ? "–" : `${Math.round(value * 100)}%`
}

/** A fraction difference as signed percentage points, e.g. "+10 pts". */
export function formatPoints(diff: number | null | undefined): string {
  if (diff == null) return "–"
  const pts = Math.round(diff * 100)
  return `${pts > 0 ? "+" : ""}${pts} pts`
}

/** A Wilson interval as "55–93%", "–" when absent. */
export function formatInterval(interval: readonly number[] | null | undefined): string {
  if (!interval || interval.length < 2) return "–"
  return `${Math.round(interval[0] * 100)}–${formatPercent(interval[1])}`
}

/** The first seven characters of a commit, "–" when absent. */
export function shortCommit(commit: string | null | undefined): string {
  return commit ? commit.slice(0, 7) : "–"
}

export function formatEuro(value: number | null | undefined): string {
  return value == null ? "–" : `€${value.toFixed(2)}`
}

/** "5 min ago", "3 h ago", "2 d ago". */
export function relativeTime(value: string, now: number = Date.now()): string {
  const minutes = Math.max(0, Math.round((now - new Date(value).getTime()) / 60_000))
  if (minutes < 1) return "just now"
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} h ago`
  return `${Math.floor(hours / 24)} d ago`
}

/** Whether the timestamp lies more than `ms` in the past. */
export function isOlderThan(value: string, ms: number, now: number = Date.now()): boolean {
  return now - new Date(value).getTime() > ms
}
