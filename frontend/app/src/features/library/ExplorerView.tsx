/** The Explorer view of the project's items, one foldable section per kind. */
import { ChevronDown, ChevronRight, ListFilter, Plus } from "lucide-react"
import { useState } from "react"
import { IconButton } from "@/components/icon-button"
import { EmptyList } from "@/components/list-rows"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Item } from "@/components/ui/item"
import { ViewPanel } from "@/components/view-panel"
import { openTab, type TabDescriptor, type TabKindId } from "@/workspace"
import { useFolds } from "./folds"
import { LibraryFilter } from "./LibraryFilter"
import { LIBRARY_KINDS } from "./model"
import { useLibrary } from "./use-library"
import { useProjectListing } from "./use-project-listing"

const NO_KINDS: readonly TabKindId[] = []

export function ExplorerView({
  projectId,
  onClose,
  onPick,
}: {
  projectId: string
  onClose: () => void
  onPick: () => void
}) {
  const [filtering, setFiltering] = useState(false)
  const [query, setQuery] = useState("")
  const [kinds, setKinds] = useState(NO_KINDS)
  const closed = useFolds((s) => s.closed[projectId] ?? NO_KINDS)
  const toggle = useFolds((s) => s.toggle)
  const lists = useProjectListing(projectId)
  const onOpen = (desc: TabDescriptor) => {
    openTab(desc)
    onPick()
  }
  const { sections, ctx, renderSection } = useLibrary({
    projectId,
    lists,
    query,
    kinds,
    onOpen,
  })

  // From the kinds, not the sections, which the filter narrows.
  const actions = LIBRARY_KINDS.flatMap((kind, i) =>
    lists[i].unavailable ? [] : kind.explorer!.categoryActions(ctx),
  )
  const searching = query.trim() !== ""

  const toggleFilter = () => {
    setFiltering(!filtering)
    setQuery("")
    setKinds(NO_KINDS)
  }

  return (
    <ViewPanel
      title="Explorer"
      onClose={onClose}
      actions={
        <>
          <IconButton
            label="Filter"
            variant="muted"
            aria-expanded={filtering}
            onClick={toggleFilter}
          >
            <ListFilter />
          </IconButton>
          {actions.length > 0 && (
            <DropdownMenu>
              <DropdownMenuTrigger render={<IconButton label="Add" variant="muted" />}>
                <Plus />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {actions.map((a) => (
                  <DropdownMenuItem
                    key={a.label}
                    onClick={() => {
                      a.onSelect()
                      onPick()
                    }}
                  >
                    <a.icon />
                    {a.label}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </>
      }
      toolbar={
        filtering && (
          <LibraryFilter
            lists={lists}
            query={query}
            onQueryChange={setQuery}
            kinds={kinds}
            onKindsChange={setKinds}
          />
        )
      }
    >
      {sections.length === 0 && <EmptyList className="px-2">Nothing matches</EmptyList>}
      {sections.map((section) => {
        const folded = !searching && closed.includes(section.kind)
        const labelId = `explorer-${section.kind}`
        const loaded = lists.some((l) => l.kind === section.kind && l.items)
        const Chevron = folded ? ChevronRight : ChevronDown
        return (
          <div
            key={section.kind}
            className="flex flex-col gap-px"
            role="group"
            aria-labelledby={labelId}
          >
            <Item
              variant="view"
              size="xs"
              render={
                <button
                  type="button"
                  aria-expanded={!folded}
                  // A search holds every section open, so a click must not fold one unseen.
                  onClick={() => !searching && toggle(projectId, section.kind)}
                />
              }
              className="h-7 w-full flex-nowrap border-0 text-left text-panel"
            >
              <Chevron className="size-3.5 shrink-0" />
              <span id={labelId} className="min-w-0 flex-1 truncate">
                {section.label}
              </span>
              {loaded && (
                <span className="text-2xs tabular-nums text-muted-foreground">{section.count}</span>
              )}
            </Item>
            {!folded && renderSection(section)}
          </div>
        )
      })}
    </ViewPanel>
  )
}
