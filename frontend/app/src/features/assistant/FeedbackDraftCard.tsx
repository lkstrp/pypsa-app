/** The card the assistant's feedback draft renders as: preview it, send it as is, or open the dialog. */
import { useQuery } from "@tanstack/react-query"
import { Check, Loader2 } from "lucide-react"
import { useLocation } from "react-router"
import { EmbedCard } from "@/components/embed-card"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { collectEnvironment } from "../feedback/environment"
import { buildReport } from "../feedback/report"
import { markDraftSent, useDraftSent } from "../feedback/sent-drafts"
import { buildSnapshot } from "../feedback/snapshot"
import { sessionViewQuery, useSendFeedback } from "@/lib/api/queries"
import type { FeedbackDraftPart } from "@/lib/api/types"
import { snapshotEvidence } from "@/lib/evidence"
import { useAuth } from "@/lib/stores/auth"
import { showDialog } from "@/lib/stores/dialogs"
import { useProjectId } from "@/workspace"
import { useProjectSessions } from "./sessions"

const KIND_LABEL = { bug: "Bug", idea: "Idea", other: "Other" } as const

function includesLine(part: FeedbackDraftPart, route: string, hasSession: boolean): string {
  const requestIds = snapshotEvidence().api_failures.filter((f) => f.request_id).length
  const names = [...new Set(part.context.tool_calls.map((c) => c.name))]
  const items = [
    ...(names.length ? [`tool calls (${names.join(", ")})`] : []),
    `${requestIds} request id${requestIds === 1 ? "" : "s"}`,
    route,
    ...(hasSession ? ["session"] : []),
  ]
  return `Includes: ${items.join(", ")}`
}

export function FeedbackDraftCard({ part }: { part: FeedbackDraftPart }) {
  const { feedbackEnabled, feedbackTranscript: local, version } = useAuth()
  const { pathname: route } = useLocation()
  const sessionId = useProjectSessions(useProjectId()).activeId ?? undefined
  const sent = useDraftSent(part.id)
  const send = useSendFeedback()
  // Cached only: the card never starts a transcript fetch of its own.
  const transcript = useQuery({
    ...sessionViewQuery(sessionId),
    enabled: false,
    throwOnError: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })

  if (!feedbackEnabled) return null

  const submit = () => {
    const evidence = snapshotEvidence()
    send.mutate(
      buildReport({
        kind: part.kind,
        comment: part.comment,
        contact: "",
        diagnostics: true,
        route,
        userAgent: navigator.userAgent,
        sessionId,
        evidence,
        environment: collectEnvironment(evidence.recent_routes),
        snapshot: local && transcript.data ? buildSnapshot(transcript.data) : null,
        images: [],
        draft: { origin: "assistant", assistant: part.context },
      }),
      { onSuccess: () => markDraftSent(part.id) },
    )
  }

  const seeMore = () =>
    showDialog({
      kind: "feedback",
      prefill: {
        draftId: part.id,
        kind: part.kind,
        comment: part.comment,
        origin: "assistant",
        assistant: part.context,
      },
    })

  return (
    <EmbedCard className="mx-auto flex w-full max-w-3xl flex-col gap-2 p-3 text-sm">
      <Badge variant="muted" className="self-start">
        {KIND_LABEL[part.kind]}
      </Badge>
      <p className="line-clamp-5 whitespace-pre-wrap">{part.comment}</p>
      <p className="text-2xs text-muted-foreground">{includesLine(part, route, !!sessionId)}</p>
      {sent ? (
        <p className="flex items-center gap-1.5 text-xs text-success">
          <Check className="size-3" /> Sent
        </p>
      ) : (
        <>
          {send.isError && (
            <p role="alert" className="text-xs text-destructive">
              {send.error.message}
            </p>
          )}
          <div className="flex items-center gap-2">
            <Button size="sm" disabled={send.isPending || !version} onClick={submit}>
              {send.isPending && <Loader2 className="animate-spin" />}
              Send
            </Button>
            <Button size="sm" variant="outline" disabled={send.isPending} onClick={seeMore}>
              See more
            </Button>
          </div>
        </>
      )}
    </EmbedCard>
  )
}
