import createClient, { type Middleware } from "openapi-fetch"
import type { Readable } from "openapi-typescript-helpers"
import { recordApiFailure } from "../evidence"
import { hasUserLeft } from "../user-storage"
import { ApiError, LOCAL_TOKEN_REQUIRED, NetworkError } from "./errors"
import type { paths } from "./schema"

/** Send an expired session to the login page, back to where it was. */
async function redirectOnUnauthorized(response: Response, url: string) {
  if (
    response.status === 401 &&
    !url.includes("/auth/") &&
    !window.location.pathname.startsWith("/login")
  ) {
    // A local app has no login page, the auth provider says what to do instead.
    const body = await response
      .clone()
      .json()
      .catch(() => null)
    if (body?.code === LOCAL_TOKEN_REQUIRED) return
    const { pathname, search, hash } = window.location
    const next = encodeURIComponent(pathname + search + hash)
    window.location.assign(`/login?next=${next}`)
  }
}

const authRedirect: Middleware = {
  async onResponse({ response, request }) {
    await redirectOnUnauthorized(response, request.url)
    return response
  },
}

/** Remember non-2xx responses for the feedback report: no bodies, no query string. */
const failureEvidence: Middleware = {
  async onResponse({ response, request }) {
    if (!response.ok) {
      recordApiFailure({
        method: request.method,
        path: new URL(request.url).pathname,
        status: response.status,
        request_id: response.headers.get("X-Request-ID"),
      })
    }
    return response
  },
}

export const api = createClient<paths>({
  baseUrl: "/",
  credentials: "include",
  // Look fetch up per call instead of capturing it when this module loads, so a
  // test can stand in for the network without reordering imports.
  // A TypeError means no response, an abort or timeout stays as is.
  fetch: async (request) => {
    // A pending edit must not go out under the next user's session.
    if (hasUserLeft() && request.method !== "GET")
      throw new NetworkError("The signed-in user may have changed.")
    try {
      return await globalThis.fetch(request)
    } catch (error) {
      throw error instanceof TypeError ? new NetworkError(error) : error
    }
  },
})
api.use(authRedirect)
api.use(failureEvidence)

/** An ApiError from a failed result: an object body is kept whole, its string `detail` becomes the message. */
function toApiError(result: { error?: unknown; response: Response }): ApiError {
  const { error, response } = result
  if (typeof error === "object" && error !== null) {
    const body = error as Record<string, unknown>
    return new ApiError(response.status, typeof body.detail === "string" ? body.detail : "", body)
  }
  return new ApiError(
    response.status,
    typeof error === "string" && error ? error : response.statusText,
  )
}

/**
 * Unwrap an openapi-fetch result, throwing a normalized ApiError on failure.
 * Every endpoint in the schema answers 2xx with a JSON body, so a missing body
 * is a broken response rather than a `T` — it throws instead of handing back
 * `undefined` wearing `T`'s type.
 */
export function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
  if (result.error !== undefined || !result.response.ok) throw toApiError(result)
  if (result.data === undefined) {
    throw new ApiError(result.response.status, "Empty response body")
  }
  return result.data
}

/**
 * `unwrap` for a response with fixed-length tuples, which openapi-fetch's `Readable` flattens to `number[]`.
 */
export function unwrapSchema<T>(result: {
  data?: Readable<T>
  error?: unknown
  response: Response
}): T {
  return unwrap(result) as T
}

/**
 * The same normalized error, for the 204 endpoints that answer with no body.
 * unwrap treats a missing body as broken, which is right for the JSON reads but
 * wrong here, so these calls check the status and return nothing.
 */
export function unwrapVoid(result: { error?: unknown; response: Response }): void {
  if (result.error !== undefined || !result.response.ok) throw toApiError(result)
}
