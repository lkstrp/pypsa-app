import { X } from "lucide-react"
import { useState } from "react"
import { EmbedCard } from "@/components/embed-card"
import { IconButton } from "@/components/icon-button"
import { Badge } from "@/components/ui/badge"
import type { StudyView } from "@/lib/api/types"
import { humanize } from "@/lib/format"
import { readString, writeString } from "@/lib/storage"

const DISMISSED_KEY = "pypsa-study-review-dismissed:"

/** A review carries no id, so its whole content is its identity, hashed to keep storage small. */
function reviewMark(review: NonNullable<StudyView["review"]>): string {
  const s = JSON.stringify(review)
  let h = 0
  for (let i = 0; i < s.length; i++) h = (Math.imul(31, h) + s.charCodeAt(i)) | 0
  return h.toString(36)
}

/**
 * The chat pane's read of the study's bundle review: the reviewer's summary, a
 * stale badge once the bundle changed after it, then each finding with its
 * severity, target, problem, evidence and proposed fix. Renders nothing until
 * a review is stored. Dismissing it hides this review per browser; the next
 * review of the study shows again.
 */
export function StudyReviewCard({ study }: { study: StudyView | null | undefined }) {
  // Kept in state too, so the card closes where storage is blocked.
  const [dismissed, setDismissed] = useState<string | null>(null)
  const review = study?.review
  if (!study || !review) return null

  const key = DISMISSED_KEY + study.id
  const mark = reviewMark(review)
  if (dismissed === key + mark || readString(key) === mark) return null

  const dismiss = () => {
    writeString(key, mark)
    setDismissed(key + mark)
  }

  return (
    <EmbedCard className="mx-auto w-full max-w-3xl divide-y overflow-hidden">
      <div className="flex flex-wrap items-start gap-2.5 px-2.5 py-1.5 text-2xs">
        <span className="min-w-0 flex-1 font-medium">{review.plain_summary}</span>
        {!study.review_current && (
          <Badge size="sm" variant="warning">
            Stale
          </Badge>
        )}
        <Badge size="sm" variant={review.dry_run_ok ? "success" : "destructive"}>
          {review.dry_run_ok ? "Dry run passed" : "Dry run failed"}
        </Badge>
        <IconButton label="Dismiss review" onClick={dismiss} variant="ghost" size="icon-xs">
          <X className="size-3.5" />
        </IconButton>
      </div>
      {(review.findings ?? []).map((finding, i) => (
        <div key={i} className="flex flex-col gap-0.5 px-2.5 py-1.5 text-2xs">
          <div className="flex items-center gap-2">
            <Badge size="sm" variant={finding.severity === "blocking" ? "destructive" : "muted"}>
              {humanize(finding.severity)}
            </Badge>
            <span className="min-w-0 flex-1 truncate font-mono font-medium">{finding.target}</span>
          </div>
          <p>{finding.problem}</p>
          <p className="font-mono text-muted-foreground">{finding.evidence}</p>
          {finding.fix && (
            <p className="text-muted-foreground">
              Fix: set <span className="font-mono">{finding.fix.key}</span> in{" "}
              <span className="font-mono">{finding.fix.file}</span> to{" "}
              <span className="font-mono">{finding.fix.new_value}</span> ({finding.fix.why})
            </p>
          )}
        </div>
      ))}
    </EmbedCard>
  )
}
