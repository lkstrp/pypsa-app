/** A figure the agent placed on a board, linking to its entry on the scope's board. */
import { BarChart3 } from "lucide-react"
import { Link } from "react-router"
import { ItemMedia } from "@/components/ui/item"
import { EmbedCard } from "@/components/embed-card"
import { boardScopeKey, requestBoardFocus, scopeTab } from "@/features/boards"
import type { ChartRefPart } from "@/lib/api/types"
import { kindOf, tabHref } from "@/workspace"

export function ChartRefCard({ part }: { part: ChartRefPart }) {
  const tab = scopeTab(part.scope_kind, part.project_id, part.scope_id)
  const { desc, section } = tab
  const href = tabHref(desc, { section })
  const label = kindOf(desc).sections.find((s) => s.id === section)?.label ?? section
  return (
    <EmbedCard className="w-full">
      <Link
        to={href}
        className="flex items-start gap-2.5 px-2.75 py-2.25"
        onClick={(e) => {
          const plain = e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
          if (plain) requestBoardFocus(boardScopeKey(part.scope_kind, part.scope_id), part.entry_id)
        }}
      >
        <ItemMedia variant="tile">
          <BarChart3 />
        </ItemMedia>
        <span className="min-w-0 grow">
          <span className="block text-panel font-semibold">{part.title}</span>
          {part.gist && (
            <span className="line-clamp-2 block text-caption text-muted-foreground">
              {part.gist}
            </span>
          )}
          <span className="sr-only">Open in {label}</span>
        </span>
      </Link>
    </EmbedCard>
  )
}
