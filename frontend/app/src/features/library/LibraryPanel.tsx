import { useQueryClient } from "@tanstack/react-query"
import { ChevronDown, ChevronRight, Plus } from "lucide-react"
import { Fragment, useMemo, useState } from "react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { FlyoutHint } from "@/components/flyout-hint"
import { EmptyList } from "@/components/list-rows"
import { SearchInput } from "@/components/list-controls"
import { Item } from "@/components/ui/item"
import { Toggle } from "@/components/ui/toggle"
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { IconButton } from "@/components/icon-button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { useProject } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import {
  kindOf,
  tabKey,
  unseenLabels,
  useOpenDescriptors,
  useRenameStore,
  useUnseenMap,
  type TabDescriptor,
  type TabKindId,
} from "@/workspace"
import { AttentionDot, LibraryRow } from "./LibraryRow"
import {
  buildLibrary,
  LIBRARY_KINDS,
  type KindList,
  type LibraryGroup,
  type LibraryRow as RowModel,
} from "./model"

/** A foldable group's header: a toggle button, with the group's menu on right-click. */
function GroupHeader({
  group,
  folded,
  onToggle,
}: {
  group: LibraryGroup
  folded: boolean
  onToggle: () => void
}) {
  const button = (
    <Item
      variant="row"
      size="xs"
      render={
        <button type="button" aria-expanded={!folded} title={group.title} onClick={onToggle} />
      }
      className="h-6 min-w-0 flex-nowrap gap-1 border-0 px-3 pt-1 pb-0 text-left text-xs font-medium text-muted-foreground hover:text-foreground"
    >
      {group.icon}
      <span className="truncate">{group.label}</span>
      {group.attention && <AttentionDot />}
      {folded ? (
        <ChevronRight className="ml-auto size-3 shrink-0" />
      ) : (
        <ChevronDown className="ml-auto size-3 shrink-0" />
      )}
    </Item>
  )
  if (group.menu.length === 0) return button
  return (
    <ContextMenu>
      <ContextMenuTrigger render={<div />}>{button}</ContextMenuTrigger>
      <ContextMenuContent>
        {group.menu.map((item) => (
          <ContextMenuItem
            key={item.label}
            variant={item.destructive ? "destructive" : "default"}
            onClick={item.onSelect}
          >
            <item.icon className="size-4" />
            {item.label}
          </ContextMenuItem>
        ))}
      </ContextMenuContent>
    </ContextMenu>
  )
}

function LibraryBody({
  projectId,
  onOpen,
}: {
  projectId: string
  onOpen: (desc: TabDescriptor) => void
}) {
  const { data: project } = useProject(projectId)
  const editable = !!project && canEdit(project.effective_role)
  const queryClient = useQueryClient()
  const renaming = useRenameStore((s) => s.renaming)
  const startRename = useRenameStore((s) => s.startRename)
  const openDescs = useOpenDescriptors()
  const unseenMap = useUnseenMap()
  const [query, setQuery] = useState("")
  const [kinds, setKinds] = useState<readonly TabKindId[]>([])
  const [expandedMore, setExpandedMore] = useState<ReadonlySet<string>>(new Set())
  // Groups the user folded or unfolded against their default.
  const [toggledGroups, setToggledGroups] = useState<ReadonlySet<string>>(new Set())

  // Labels come from the kind's section declaration, which needs the open tab's descriptor.
  const unseen = useMemo(() => {
    const out: Record<string, readonly string[]> = {}
    for (const desc of openDescs) {
      const key = tabKey(desc)
      const ids = unseenMap[key]
      if (ids) out[key] = unseenLabels(desc, ids)
    }
    return out
  }, [openDescs, unseenMap])

  // Fixed loop over a static table, so hook order is stable.
  const lists: KindList[] = LIBRARY_KINDS.map((kind) => ({
    kind: kind.id as TabKindId,
    ...kind.explorer!.useList(projectId),
  }))

  const sections = useMemo(
    () =>
      buildLibrary({
        projectId,
        lists,
        query,
        kinds,
        canEdit: editable,
        open: onOpen,
        startRename,
        queryClient,
        unseen,
      }),
    // `lists` is rebuilt each render but changes only with the queries.
    // oxfmt-ignore
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [projectId, ...lists.flatMap((l) => [l.items, l.unavailable, l.groupSource]), query, kinds, editable, onOpen, startRename, queryClient, unseen],
  )

  /** The commit of an inline rename running on this row, when its kind can rename. */
  const rowRename = (row: RowModel): ((name: string) => void) | null => {
    if (!editable || renaming?.where !== "row") return null
    if (renaming.kind !== row.kind || renaming.key !== row.id) return null
    const explorer = kindOf(row.desc).explorer
    const item = lists
      .find((l) => l.kind === row.kind)
      ?.items?.find((i) => {
        const desc = explorer?.rowOf(i, projectId).desc
        return desc && kindOf(desc).key(desc) === row.id
      })
    if (!explorer?.rename || item === undefined) return null
    const ctx = { projectId, canEdit: editable, open: onOpen, startRename, queryClient }
    return (name) => explorer.rename!(item, name, ctx)
  }

  const renderRow = (row: RowModel) => (
    <LibraryRow
      key={row.key}
      row={row}
      rename={row.note ? null : rowRename(row)}
      onOpen={() => onOpen(row.desc)}
    />
  )

  // No count until every list has landed, so it does not climb from zero.
  const loading = lists.some((l) => !l.unavailable && l.items === undefined)
  const total = lists.reduce((n, l) => n + (l.unavailable ? 0 : (l.items?.length ?? 0)), 0)

  const toggleKind = (id: TabKindId) =>
    setKinds((ks) => (ks.includes(id) ? ks.filter((k) => k !== id) : [...ks, id]))

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 flex-col gap-2 px-3 pt-2 pb-1.5">
        <SearchInput
          variant="command"
          value={query}
          onChange={setQuery}
          placeholder={
            loading ? "Search library" : `Search ${total} ${total === 1 ? "thing" : "things"}`
          }
          aria-label="Search library"
        />
        <div className="flex flex-wrap gap-1.25" role="group" aria-label="Filter by kind">
          <Toggle
            variant="chip"
            size="sm"
            shape="pill"
            pressed={kinds.length === 0}
            onPressedChange={() => setKinds([])}
          >
            All
          </Toggle>
          {/* `lists` follows LIBRARY_KINDS, so an index finds the kind's list. */}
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
      <div className="min-h-0 flex-1 overflow-y-auto pb-2">
        {sections.length === 0 && <EmptyList>Nothing matches</EmptyList>}
        {sections.map((section) => (
          <div
            key={section.kind}
            className="flex flex-col"
            role="group"
            aria-labelledby={`library-${section.kind}`}
          >
            <div className="flex h-6 shrink-0 items-center gap-1 px-3">
              <span
                id={`library-${section.kind}`}
                className="text-xs font-medium text-muted-foreground"
              >
                {section.label}
              </span>
              <span className="flex-1 text-xs tabular-nums text-muted-foreground opacity-70">
                {section.count}
              </span>
              {section.actions.length > 0 && (
                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={
                      <IconButton label={`New ${section.label.toLowerCase()}`} size="icon-xs" />
                    }
                  >
                    <Plus className="size-3.5" />
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {section.actions.map((a) => (
                      <DropdownMenuItem key={a.label} onClick={a.onSelect}>
                        <a.icon className="size-4" />
                        {a.label}
                      </DropdownMenuItem>
                    ))}
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
            </div>
            {section.body.state === "empty" ? (
              <EmptyList>
                {section.body.message}
                {section.body.action && (
                  <>
                    {" · "}
                    <button
                      type="button"
                      onClick={section.body.action.run}
                      className="underline-offset-2 hover:text-foreground hover:underline"
                    >
                      {section.body.action.label}
                    </button>
                  </>
                )}
              </EmptyList>
            ) : section.body.state === "loading" ? null : (
              [
                ...section.body.loose.map(renderRow),
                ...section.body.groups.map((group) => {
                  const key = `${section.kind}:${group.id}`
                  // A search opens every group, so earlier toggles must not fold one shut over a match.
                  const folded =
                    group.foldable &&
                    query.trim() === "" &&
                    group.defaultFolded !== toggledGroups.has(key)
                  return (
                    <Fragment key={key}>
                      {group.foldable ? (
                        <GroupHeader
                          group={group}
                          folded={folded}
                          onToggle={() =>
                            setToggledGroups((s) => {
                              const next = new Set(s)
                              if (!next.delete(key)) next.add(key)
                              return next
                            })
                          }
                        />
                      ) : (
                        <div
                          className="truncate px-3 pt-1 font-mono text-2xs text-muted-foreground"
                          title={group.title ?? (group.label || "project root")}
                        >
                          {group.label || "/"}
                        </div>
                      )}
                      {!folded && group.rows.map(renderRow)}
                      {!folded &&
                        group.more.length > 0 &&
                        (expandedMore.has(key) ? (
                          group.more.map(renderRow)
                        ) : (
                          <button
                            type="button"
                            onClick={() => setExpandedMore((s) => new Set(s).add(key))}
                            className="h-6 truncate pr-3 pl-8 text-left text-2xs text-muted-foreground hover:text-foreground"
                          >
                            {`${group.more.length} more`}
                          </button>
                        ))}
                    </Fragment>
                  )
                }),
              ]
            )}
          </div>
        ))}
      </div>
      <FlyoutHint>Click opens in the focused pane · drag onto any pane or gap</FlyoutHint>
    </div>
  )
}

/** The current project's library: a search field, kind filters and one section per kind. */
export function LibraryPanel({
  projectId,
  onOpen,
}: {
  projectId: string
  onOpen: (desc: TabDescriptor) => void
}) {
  return (
    <QueryBoundary resetKey={projectId} notFound={null}>
      <LibraryBody projectId={projectId} onOpen={onOpen} />
    </QueryBoundary>
  )
}
