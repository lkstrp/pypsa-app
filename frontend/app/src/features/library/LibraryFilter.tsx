/** The search field and kind chips over a library list. */
import { SearchInput } from "@/components/list-controls"
import { Toggle } from "@/components/ui/toggle"
import type { TabKindId } from "@/workspace"
import { LIBRARY_KINDS, type KindList } from "./model"

export function LibraryFilter({
  lists,
  query,
  onQueryChange,
  kinds,
  onKindsChange,
}: {
  /** In `LIBRARY_KINDS` order, so an index finds the kind's list. */
  lists: readonly KindList[]
  query: string
  onQueryChange: (query: string) => void
  kinds: readonly TabKindId[]
  onKindsChange: (kinds: readonly TabKindId[]) => void
}) {
  // No count until every list has landed, so it does not climb from zero.
  const loading = lists.some((l) => !l.unavailable && l.items === undefined)
  const total = lists.reduce((n, l) => n + (l.unavailable ? 0 : (l.items?.length ?? 0)), 0)
  const toggleKind = (id: TabKindId) =>
    onKindsChange(kinds.includes(id) ? kinds.filter((k) => k !== id) : [...kinds, id])

  return (
    <div className="flex shrink-0 flex-col gap-2 px-3 pt-2 pb-1.5">
      <SearchInput
        variant="command"
        // Below md the input keeps its 16px, under which iOS zooms in on focus.
        inputClassName="max-md:h-11 md:text-panel"
        value={query}
        onChange={onQueryChange}
        autoFocus
        placeholder={
          loading ? "Search library" : `Search ${total} ${total === 1 ? "thing" : "things"}`
        }
        aria-label="Search library"
      />
      <div
        className="flex flex-wrap gap-1.25 max-md:[&_button]:min-h-11"
        role="group"
        aria-label="Filter by kind"
      >
        <Toggle
          variant="chip"
          size="sm"
          shape="pill"
          pressed={kinds.length === 0}
          onPressedChange={() => onKindsChange([])}
        >
          All
        </Toggle>
        {LIBRARY_KINDS.filter((_, i) => !lists[i].unavailable).map((kind) => {
          const id = kind.id as TabKindId
          return (
            <Toggle
              key={id}
              variant="chip"
              size="sm"
              shape="pill"
              pressed={kinds.includes(id)}
              onPressedChange={() => toggleKind(id)}
            >
              {kind.explorer!.label}
            </Toggle>
          )
        })}
      </div>
    </div>
  )
}
