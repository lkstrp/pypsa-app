/** The code of a local app refusing a request that carries no token of this start. */
export const LOCAL_TOKEN_REQUIRED = "local_token_required"

/** Sentences for the statuses a user can do something about. */
const STATUS_MESSAGE: Record<number, string> = {
  401: "Your session has expired. Sign in again to continue.",
  403: "You do not have permission to do that.",
  404: "That is no longer there.",
  409: "Someone else changed this first. Reload to see the current version.",
  413: "That file is too large for this server.",
  429: "Too many requests. Wait a moment and try again.",
}

/**
 * A failed request. `message` is the sentence to show: the server's detail
 * string when it sent one (the most specific thing available), else the status
 * table, else a generic line. A FastAPI 422 body is a list of {loc, msg, type},
 * readable to nobody, so it arrives here with an empty detail.
 */
export class ApiError extends Error {
  status: number
  detail: string
  code: string | undefined
  body: Record<string, unknown>

  constructor(status: number, detail: string, body: Record<string, unknown> = {}) {
    super(
      detail ||
        STATUS_MESSAGE[status] ||
        (status >= 500
          ? "The server had a problem. Try again in a moment."
          : "That request was not accepted."),
    )
    this.name = "ApiError"
    this.status = status
    this.detail = detail
    this.body = body
    this.code = typeof body.code === "string" ? body.code : undefined
  }
}

/** A request that never reached the server or got no response. */
export class NetworkError extends Error {
  constructor(cause: unknown) {
    super("The network request failed.", { cause })
    this.name = "NetworkError"
  }
}

/** A failed request: an error answer, no answer, or an abort or timeout the client passes through. */
export type RequestFailure = ApiError | NetworkError | DOMException

/** Whether an error came from a request rather than from code, such as a render crash or a stale chunk. */
export function isRequestFailure(error: unknown): error is RequestFailure {
  if (error instanceof ApiError || error instanceof NetworkError) return true
  return (
    error instanceof DOMException && (error.name === "TimeoutError" || error.name === "AbortError")
  )
}

/** Whether the server's answer is final, a 4xx that asking again will not change. */
export function isRefusal(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 408 &&
    error.status !== 429
  )
}

/** Whether a failure is the server saying the thing is not there. */
export function isNotFound(error: unknown): boolean {
  return error instanceof ApiError && error.status === 404
}
