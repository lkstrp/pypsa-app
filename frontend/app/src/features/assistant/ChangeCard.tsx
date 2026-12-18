import { FileDiff } from "lucide-react"
import { Separator } from "@/components/ui/separator"
import { EmbedCard } from "@/components/embed-card"
import type { ChangeCardPart } from "@/lib/api/types"

/** At most this many file rows show, the rest fold into a "+N more" line. */
const MAX_ROWS = 5

/** The turn's one-line summary of what it changed in the workflow tree. */
export function ChangeCard({ part }: { part: ChangeCardPart }) {
  const shown = part.files.slice(0, MAX_ROWS)
  const extra = part.files.length - shown.length

  return (
    <EmbedCard className="flex w-full flex-col text-xs">
      <div className="flex items-center gap-1.75 px-2.5 py-1.75 font-semibold">
        <FileDiff className="size-3.5 shrink-0" />
        {part.files.length} {part.files.length === 1 ? "file" : "files"} changed
      </div>
      <Separator />
      <div className="flex flex-col py-1">
        {shown.map((f) => (
          <div key={f.path} className="flex items-center gap-2 px-2.5 py-1">
            <span className="min-w-0 grow truncate font-mono text-muted-foreground">{f.path}</span>
            <span className="shrink-0 tabular-nums">
              <span className="text-success">+{f.additions ?? 0}</span>{" "}
              <span className="text-destructive">-{f.deletions ?? 0}</span>
            </span>
          </div>
        ))}
        {extra > 0 && <div className="px-2.5 py-1 text-muted-foreground">+{extra} more</div>}
      </div>
    </EmbedCard>
  )
}
