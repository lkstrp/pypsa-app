/** A figure the agent placed on a board, linking to it. A plain click shows it on the stage. */
import { BarChart3 } from "lucide-react"
import { useEffect } from "react"
import { Link } from "react-router"
import { ItemMedia } from "@/components/ui/item"
import { EmbedCard } from "@/components/embed-card"
import type { ChartRefPart } from "@/lib/api/types"
import { addressTab, highlightTab, kindOf, reveal, tabHref, tabKey } from "@/workspace"

export function ChartRefCard({ part }: { part: ChartRefPart }) {
  const tab = addressTab(part.address, part.project_id)
  const key = tab ? tabKey(tab.desc) : null
  useEffect(() => () => highlightTab(null), [])
  if (!tab || key === null) return null
  const { desc, section, fields } = tab
  const href = tabHref(desc, fields)
  const label = kindOf(desc).sections.find((s) => s.id === section)?.label ?? section
  return (
    <EmbedCard className="w-full">
      <Link
        to={href}
        onPointerEnter={() => highlightTab(key)}
        onPointerLeave={() => highlightTab(null)}
        onFocus={() => highlightTab(key)}
        onBlur={() => highlightTab(null)}
        className="flex items-start gap-2.5 px-2.75 py-2.25"
        onClick={(e) => {
          const plain = e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
          if (plain && reveal(part.address, part.project_id)) e.preventDefault()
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
