import type { components } from "@/lib/api/schema"
import { Toggle } from "@/components/ui/toggle"
import { topicIcon } from "./topic-icon"

/** Study-topic tiles, at most one picked, owned by the caller. */
export function TopicTiles({
  topics,
  picked,
  onPick,
  disabled = false,
}: {
  topics: components["schemas"]["TopicTile"][]
  picked: string | null
  onPick: (id: string | null) => void
  disabled?: boolean
}) {
  if (topics.length === 0) return null
  return (
    <div role="group" aria-label="Study topics" className="flex flex-wrap gap-1.5">
      {topics.map((t) => {
        const Icon = topicIcon(t.id)
        const isPicked = picked === t.id
        return (
          <Toggle
            key={t.id}
            variant="chip"
            shape="pill"
            disabled={disabled}
            title={t.question}
            pressed={isPicked}
            onPressedChange={() => onPick(isPicked ? null : t.id)}
            className="max-md:min-h-11"
          >
            <Icon className="size-3.5" />
            {t.title}
          </Toggle>
        )
      })}
    </div>
  )
}
