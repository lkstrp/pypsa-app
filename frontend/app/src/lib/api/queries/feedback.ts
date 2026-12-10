/** The Send feedback report, relayed by the app to the console. */
import { useMutation } from "@tanstack/react-query"
import { api, unwrapVoid } from "../client"
import { ApiError } from "../errors"
import type { FeedbackReport } from "../types"

function retryHint(seconds: number): string {
  if (seconds >= 120) return `Try again in ${Math.ceil(seconds / 60)} minutes.`
  return seconds >= 60 ? "Try again in a minute." : "Try again in a moment."
}

/** Sends a report, any 2xx being success, with the console's `detail` and a 429's `Retry-After` wait as the error. */
export function useSendFeedback() {
  return useMutation<void, ApiError, FeedbackReport>({
    mutationFn: async (body) => {
      const result = await api.POST("/api/v1/feedback", { body })
      try {
        unwrapVoid(result)
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 429) throw error
        const seconds = Number(result.response.headers.get("Retry-After"))
        if (!Number.isFinite(seconds) || seconds <= 0) throw error
        throw new ApiError(429, `${error.message} ${retryHint(seconds)}`, error.body)
      }
    },
  })
}
