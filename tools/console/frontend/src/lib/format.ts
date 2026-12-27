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

/** A duration in ms, seconds or its two largest units, a dash when absent. */
export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "–"
  if (ms < 1000) return `${Math.round(ms)} ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`
  const seconds = Math.round(ms / 1000)
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} min ${seconds % 60} s`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} h ${minutes % 60} min`
  return `${Math.floor(hours / 24)} d ${hours % 24} h`
}

const WEEK_PATTERN = /^(\d{4})-W(\d{2})$/
const JAN_4 = 4
const DAYS_PER_WEEK = 7

/** The Monday of an ISO week string like `2026-W51`, as "Dec 14, 2026". An unparsable string comes back as given. */
export function weekStart(week: string): string {
  const match = WEEK_PATTERN.exec(week)
  if (!match) return week
  const year = Number(match[1])
  const isoWeek = Number(match[2])
  // Week 1 holds Jan 4th; step back to its Monday, then forward whole weeks.
  const jan4 = new Date(Date.UTC(year, 0, JAN_4))
  const mondayOffset = (jan4.getUTCDay() + 6) % DAYS_PER_WEEK
  const monday = new Date(Date.UTC(year, 0, JAN_4 - mondayOffset + (isoWeek - 1) * DAYS_PER_WEEK))
  return monday.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" })
}
