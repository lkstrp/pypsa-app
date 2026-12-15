/** In-memory ring of recent client errors and failed API calls, read through `snapshotEvidence()`. */
import type { components } from "./api/schema"

type ClientError = components["schemas"]["ClientError"]
type ApiFailure = components["schemas"]["ApiFailure"]

const RING_SIZE = 50
const ROUTE_RING_SIZE = 10
const MAX_MESSAGE = 2000
// Mirrors the relay's per-route cap (_URL_MAX in schemas/feedback.py).
const MAX_ROUTE = 2048

let clientErrors: ClientError[] = []
let clientWarnings: ClientError[] = []
let recentRoutes: string[] = []
let apiFailures: ApiFailure[] = []
let uninstall: (() => void) | null = null

function push<T>(ring: T[], entry: T): T[] {
  const next = [...ring, entry]
  return next.length > RING_SIZE ? next.slice(next.length - RING_SIZE) : next
}

function describe(value: unknown): string {
  if (value instanceof Error) return String(value)
  if (typeof value === "string") return value
  try {
    return JSON.stringify(value) ?? String(value)
  } catch {
    return String(value)
  }
}

function recordClientError(kind: "console" | "error" | "rejection", message: string) {
  clientErrors = push(clientErrors, {
    at: new Date().toISOString(),
    kind,
    message: message.slice(0, MAX_MESSAGE),
  })
}

function recordClientWarning(message: string) {
  clientWarnings = push(clientWarnings, {
    at: new Date().toISOString(),
    kind: "warn",
    message: message.slice(0, MAX_MESSAGE),
  })
}

/** Append a pathname, cut to the relay's limit, to the route history, skipping a repeat of the last one. */
export function recordRoute(pathname: string) {
  const route = pathname.slice(0, MAX_ROUTE)
  if (recentRoutes[recentRoutes.length - 1] === route) return
  recentRoutes = [...recentRoutes, route].slice(-ROUTE_RING_SIZE)
}

export function recordApiFailure(failure: Omit<ApiFailure, "at">) {
  apiFailures = push(apiFailures, { at: new Date().toISOString(), ...failure })
}

/** Start collecting client errors; safe to call more than once. */
export function installEvidence() {
  if (uninstall) return
  const original = console.error
  const originalWarn = console.warn
  const onError = (event: ErrorEvent) => {
    recordClientError("error", event.message || describe(event.error))
  }
  const onRejection = (event: PromiseRejectionEvent) => {
    recordClientError("rejection", describe(event.reason))
  }
  console.error = (...args: unknown[]) => {
    recordClientError("console", args.map(describe).join(" "))
    original.apply(console, args)
  }
  console.warn = (...args: unknown[]) => {
    recordClientWarning(args.map(describe).join(" "))
    originalWarn.apply(console, args)
  }
  window.addEventListener("error", onError)
  window.addEventListener("unhandledrejection", onRejection)
  uninstall = () => {
    console.error = original
    console.warn = originalWarn
    window.removeEventListener("error", onError)
    window.removeEventListener("unhandledrejection", onRejection)
  }
}

export function snapshotEvidence(): {
  client_errors: ClientError[]
  client_warnings: ClientError[]
  recent_routes: string[]
  api_failures: ApiFailure[]
} {
  return {
    client_errors: [...clientErrors],
    client_warnings: [...clientWarnings],
    recent_routes: [...recentRoutes],
    api_failures: [...apiFailures],
  }
}

/** Test only: empty every ring and allow `installEvidence` to run again. */
export function resetEvidenceForTests() {
  clientErrors = []
  clientWarnings = []
  recentRoutes = []
  apiFailures = []
  uninstall?.()
  uninstall = null
}
