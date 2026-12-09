/** The Send feedback report, relayed by the app to the console. */
import { useMutation } from "@tanstack/react-query"
import { api, unwrap } from "../client"
import { ApiError } from "../errors"
import type { FeedbackReport } from "../types"

function retryHint(seconds: number): string {
  if (seconds >= 120) return `Try again in ${Math.ceil(seconds / 60)} minutes.`
  return seconds >= 60 ? "Try again in a minute." : "Try again in a moment."
}

/** Sends a report; the error message is the console's `detail`, plus the `Retry-After` wait on a 429. */
export function useSendFeedback() {
  return useMutation<unknown, ApiError, FeedbackReport>({
    mutationFn: async (body) => {
      const result = await api.POST("/api/v1/feedback", { body })
      try {
        return unwrap(result)
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 429) throw error
        const seconds = Number(result.response.headers.get("Retry-After"))
        if (!Number.isFinite(seconds) || seconds <= 0) throw error
        throw new ApiError(429, `${error.message} ${retryHint(seconds)}`, error.body)
      }
    },
  })
}
