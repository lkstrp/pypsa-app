/** Sections, group folds and section rows behind a list of the library. */
import { useQueryClient } from "@tanstack/react-query"
import { Fragment, useMemo, useState } from "react"
import { EmptyList } from "@/components/list-rows"
import { useProject } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import {
  kindOf,
  tabKey,
  unseenLabels,
  useOpenDescriptors,
  useRenameStore,
  useShownKeys,
  useUnseenMap,
  type ExplorerCtx,
  type TabDescriptor,
  type TabKindId,
} from "@/workspace"
import { GroupHeader, LibraryRow } from "./LibraryRow"
import {
  buildLibrary,
  type KindList,
  type LibraryRow as RowModel,
  type LibrarySection,
} from "./model"

export function useLibrary({
  projectId,
  lists,
  query,
  kinds,
  onOpen,
}: {
  projectId: string
  lists: readonly KindList[]
  query: string
  kinds: readonly TabKindId[]
  onOpen: (desc: TabDescriptor) => void
}) {
  const { data: project } = useProject(projectId)
  const editable = !!project && canEdit(project.effective_role)
  const queryClient = useQueryClient()
  const renaming = useRenameStore((s) => s.renaming)
  const startRename = useRenameStore((s) => s.startRename)
  const openDescs = useOpenDescriptors()
  const shownKeys = useShownKeys()
  const unseenMap = useUnseenMap()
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
  const openKeys = useMemo(() => new Set(openDescs.map(tabKey)), [openDescs])

  const ctx: ExplorerCtx = {
    projectId,
    canEdit: editable,
    open: onOpen,
    startRename,
    queryClient,
  }
  const sections = buildLibrary({ ...ctx, lists, query, kinds, unseen })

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
    return (name) => explorer.rename!(item, name, ctx)
  }

  const renderRow = (row: RowModel) => (
    <LibraryRow
      key={row.key}
      row={row}
      rename={row.note ? null : rowRename(row)}
      onOpen={() => onOpen(row.desc)}
      active={shownKeys.has(row.key)}
      open={openKeys.has(row.key)}
    />
  )

  /** A section's body: its empty line, or its loose rows and groups. */
  const renderSection = (section: LibrarySection) => {
    const { body } = section
    if (body.state === "loading") return null
    if (body.state === "empty")
      return (
        <EmptyList className="pr-2 pl-6">
          {body.message}
          {body.action && (
            <>
              {" · "}
              <button
                type="button"
                onClick={body.action.run}
                className="underline-offset-2 hover:text-foreground hover:underline max-md:min-h-11"
              >
                {body.action.label}
              </button>
            </>
          )}
        </EmptyList>
      )
    return [
      ...body.loose.map(renderRow),
      ...body.groups.map((group) => {
        const key = `${section.kind}:${group.id}`
        // A search opens every group, so earlier toggles must not fold one shut over a match.
        const folded =
          group.foldable && query.trim() === "" && group.defaultFolded !== toggledGroups.has(key)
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
                className="truncate pt-1 pr-2 pl-6 font-mono text-2xs text-muted-foreground"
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
                  className="h-6 truncate pr-3 pl-8 text-left text-2xs text-muted-foreground hover:text-foreground max-md:min-h-11"
                >
                  {`${group.more.length} more`}
                </button>
              ))}
          </Fragment>
        )
      }),
    ]
  }

  return { sections, ctx, renderSection }
}
