/** The feedback payload assembled from the dialog's state, shared by Send and the "What's sent" view. */
import type { FeedbackAssistantContext, FeedbackReport } from "@/lib/api/types"
import type { snapshotEvidence } from "@/lib/evidence"
import type { FeedbackImage } from "./images"

interface ReportInput {
  kind: FeedbackReport["kind"]
  comment: string
  contact: string
  diagnostics: boolean
  route: string
  userAgent: string
  sessionId?: string
  evidence: ReturnType<typeof snapshotEvidence>
  environment: NonNullable<FeedbackReport["diagnostics"]>["environment"]
  snapshot: NonNullable<FeedbackReport["diagnostics"]>["snapshot"]
  images: FeedbackImage[]
  draft?: { origin: "assistant"; assistant: FeedbackAssistantContext }
}

/** First matching browser family, or the user agent cut to 40 chars when none match. */
export function browserName(userAgent: string): string {
  const families: [RegExp, string][] = [
    [/Edg\//, "Edge"],
    [/Firefox\//, "Firefox"],
    [/Chrome\//, "Chrome"],
    [/Safari\//, "Safari"],
  ]
  for (const [pattern, name] of families) {
    if (pattern.test(userAgent)) return name
  }
  return userAgent.slice(0, 40)
}

/** Context, evidence and snapshot only go along with diagnostics on; version and mode are added server side. */
export function buildReport(input: ReportInput): FeedbackReport {
  const { diagnostics } = input
  const { recent_routes: _routes, ...evidence } = input.evidence
  const contact = input.contact.trim()
  return {
    kind: input.kind,
    origin: input.draft?.origin ?? "dialog",
    comment: input.comment.trim(),
    ...(contact ? { contact } : {}),
    context: diagnostics
      ? {
          route: input.route,
          user_agent: input.userAgent,
          ...(input.sessionId ? { session_id: input.sessionId } : {}),
        }
      : { route: "", user_agent: "" },
    diagnostics: {
      ...(diagnostics ? evidence : { client_errors: [], client_warnings: [], api_failures: [] }),
      environment: diagnostics ? input.environment : null,
      snapshot: diagnostics ? input.snapshot : null,
      ...(diagnostics && input.draft ? { assistant: input.draft.assistant } : {}),
    },
    images: input.images.map(({ name, media_type, data }) => ({
      name,
      media_type,
      data,
    })),
  }
}
