/** The session page's left rail, one entry per conversation turn. */
import { Badge } from "@/components/ui/badge"
import type { ConversationItem, ConversationTurn } from "@/lib/api/queries"
import { formatDuration } from "@/lib/format"

interface TimelineProps {
  turns: ConversationTurn[]
  selectedIndex: number | undefined
  onSelect: (index: number) => void
}

/** The first line of the turn's opening text, or `undefined` when none was stored. */
function preview(items: ConversationItem[]): string | undefined {
  for (const item of items) {
    if ((item.type === "user_text" || item.type === "event" || item.type === "assistant_text") && item.text) {
      return item.text.split("\n", 1)[0].trim() || undefined
    }
  }
  return undefined
}

export function Timeline({ turns, selectedIndex, onSelect }: TimelineProps) {
  return (
    <aside className="flex max-h-44 w-full shrink-0 flex-col border-b border-border md:max-h-none md:w-56 md:border-r md:border-b-0">
      <div className="relative min-h-0 flex-1">
        <div className="h-full overflow-auto">
          {turns.map((turn) => (
            <button
              key={turn.index}
              type="button"
              onClick={() => onSelect(turn.index)}
              data-selected={turn.index === selectedIndex ? "" : undefined}
              className="flex w-full flex-col gap-1 border-b border-border px-3 py-2 text-left hover:bg-muted/50 data-selected:bg-muted"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-1.5">
                  {turn.failed && (
                    <span className="size-1.5 shrink-0 rounded-full bg-destructive" aria-label="turn failed" />
                  )}
                  <span className="text-xs font-medium text-muted-foreground">
                    #{turn.index + 1} {turn.prompt_kind ?? ""}
                  </span>
                </div>
                <span className="shrink-0 text-xs text-muted-foreground">{formatDuration(turn.duration_ms)}</span>
              </div>
              <p className="truncate text-sm">
                {preview(turn.items) ?? <span className="text-muted-foreground italic">no text</span>}
              </p>
              {turn.tool_calls > 0 && (
                <div className="flex flex-wrap items-center gap-1">
                  <Badge variant="outline">
                    {turn.tool_calls} tool{turn.tool_calls === 1 ? "" : "s"}
                  </Badge>
                  {turn.tool_errors > 0 && <Badge variant="destructive">{turn.tool_errors} failed</Badge>}
                </div>
              )}
            </button>
          ))}
        </div>
        <div className="pointer-events-none absolute inset-x-0 bottom-0 h-6 bg-linear-to-t from-background to-transparent md:hidden" />
      </div>
    </aside>
  )
}
