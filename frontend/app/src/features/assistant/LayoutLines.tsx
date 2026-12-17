import type { LayoutPart } from "@/lib/api/types"

/** What the assistant changed on the stage, one line per change, in the reply. */
export function LayoutLines({ part }: { part: LayoutPart }) {
  if (part.lines.length === 0) return null
  return (
    <ul className="flex flex-col gap-0.5 text-sm text-muted-foreground">
      {part.lines.map((line, i) => (
        <li key={i}>{line}</li>
      ))}
    </ul>
  )
}
