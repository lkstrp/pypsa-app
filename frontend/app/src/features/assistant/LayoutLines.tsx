import { Sparkles } from "lucide-react"
import type { LayoutPart } from "@/lib/api/types"

/** What the assistant changed on the stage, one line per change, in the reply. */
export function LayoutLines({ part }: { part: LayoutPart }) {
  if (part.lines.length === 0) return null
  return (
    <ul className="flex flex-col gap-1 text-xs text-muted-foreground">
      {part.lines.map((line, i) => (
        <li key={i} className="flex items-start gap-1">
          <Sparkles className="mt-px size-3.5 shrink-0 text-primary" aria-hidden />
          <span>{line}</span>
        </li>
      ))}
    </ul>
  )
}
