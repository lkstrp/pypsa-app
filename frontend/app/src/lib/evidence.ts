/** In-memory ring of recent client errors and failed API calls, read through `snapshotEvidence()`. */
import type { components } from "./api/schema"

type ClientError = components["schemas"]["ClientError"]
type ApiFailure = components["schemas"]["ApiFailure"]

const RING_SIZE = 50
const MAX_MESSAGE = 2000

let clientErrors: ClientError[] = []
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

export function recordApiFailure(failure: Omit<ApiFailure, "at">) {
  apiFailures = push(apiFailures, { at: new Date().toISOString(), ...failure })
}

/** Start collecting client errors; safe to call more than once. */
export function installEvidence() {
  if (uninstall) return
  const original = console.error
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
  window.addEventListener("error", onError)
  window.addEventListener("unhandledrejection", onRejection)
  uninstall = () => {
    console.error = original
    window.removeEventListener("error", onError)
    window.removeEventListener("unhandledrejection", onRejection)
  }
}

export function snapshotEvidence(): {
  client_errors: ClientError[]
  api_failures: ApiFailure[]
} {
  return { client_errors: [...clientErrors], api_failures: [...apiFailures] }
}

/** Test only: empty both rings and allow `installEvidence` to run again. */
export function resetEvidenceForTests() {
  clientErrors = []
  apiFailures = []
  uninstall?.()
  uninstall = null
}
