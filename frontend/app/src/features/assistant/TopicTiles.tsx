import type { components } from "@/lib/api/schema"
import { Surface } from "@/components/ui/surface"
import { cn } from "@/lib/utils"
import { topicIcon } from "./topic-icon"

/** Study-topic tiles, at most one picked, owned by the caller. `tone` matches the surface behind the tray. */
export function TopicTiles({
  topics,
  picked,
  onPick,
  disabled = false,
  tone,
}: {
  topics: components["schemas"]["TopicTile"][]
  picked: string | null
  onPick: (id: string | null) => void
  disabled?: boolean
  tone: "ground" | "pane"
}) {
  if (topics.length === 0) return null
  return (
    <Surface
      variant="tray"
      role="group"
      aria-label="Study topics"
      data-tone={tone}
      className="grid grid-cols-2 gap-1 p-1 md:grid-cols-3 lg:grid-cols-4"
    >
      {topics.map((t) => {
        const Icon = topicIcon(t.id)
        const isPicked = picked === t.id
        return (
          <Surface
            key={t.id}
            variant="tile"
            render={<button type="button" disabled={disabled} />}
            title={t.question}
            aria-pressed={isPicked}
            onClick={() => onPick(isPicked ? null : t.id)}
            className="group flex flex-col items-center gap-2 p-3 text-center text-sm font-medium transition-colors max-md:min-h-11 focus-visible:-outline-offset-2 disabled:pointer-events-none disabled:opacity-50"
          >
            <Icon
              className={cn(
                "size-8 transition-colors group-hover:text-foreground",
                isPicked ? "text-foreground" : "text-muted-foreground",
              )}
            />
            <span>{t.title}</span>
          </Surface>
        )
      })}
    </Surface>
  )
}
