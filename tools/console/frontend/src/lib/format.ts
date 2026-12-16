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
