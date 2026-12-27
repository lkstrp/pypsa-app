/** Live span updates for one session over `GET /api/sessions/{id}/live`, invalidating its cache. */
import { useEffect, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { keys } from "@/lib/api/queries/keys"

export type LiveStatus = "connecting" | "live" | "closed"

/** The store's `TURN_SPAN_NAME`, a turn's outermost span, which ends (and so
 * is attributed and published) only once the whole turn has finished. */
const TURN_SPAN_NAME = "turn"

/** The app's `node:<id>` span, which belongs to no turn when it has no parent. */
const NODE_SPAN_PREFIX = "node:"

export function useLiveSpans(sessionId: string): LiveStatus {
  const queryClient = useQueryClient()
  const [status, setStatus] = useState<LiveStatus>("connecting")
  // Reset to `connecting` during render rather than in the effect below when
  // `sessionId` changes (React's documented pattern for adjusting state to a
  // prop change) - the effect only ever calls `setStatus` from an event
  // listener, never synchronously on every run.
  const [subscribedTo, setSubscribedTo] = useState(sessionId)
  if (sessionId !== subscribedTo) {
    setSubscribedTo(sessionId)
    setStatus("connecting")
  }

  useEffect(() => {
    const source = new EventSource(`/api/sessions/${encodeURIComponent(sessionId)}/live`)

    const handleOpen = () => setStatus("live")
    const handleError = () => setStatus("closed")
    const handleSpan = (event: MessageEvent<string>) => {
      const span = JSON.parse(event.data) as { name: string; parent_span_id: string | null }
      const loneNode = span.name.startsWith(NODE_SPAN_PREFIX) && span.parent_span_id === null
      if (span.name !== TURN_SPAN_NAME && !loneNode) return
      // Every per-session query nests under `keys.session(id)`.
      queryClient.invalidateQueries({ queryKey: keys.session(sessionId) })
    }

    source.addEventListener("open", handleOpen)
    source.addEventListener("error", handleError)
    source.addEventListener("span", handleSpan)

    return () => {
      source.removeEventListener("open", handleOpen)
      source.removeEventListener("error", handleError)
      source.removeEventListener("span", handleSpan)
      source.close()
    }
  }, [sessionId, queryClient])

  return status
}
