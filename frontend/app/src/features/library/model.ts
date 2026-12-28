/** The library as plain data: per-kind lists and a filter in, sections of rows out. */
import type { QueryClient } from "@tanstack/react-query"
import type { ReactNode } from "react"
import {
  kindOf,
  renderers,
  tabKey,
  type ExplorerCtx,
  type ExplorerGroupSpec,
  type ExplorerRowSpec,
  type Renaming,
  type RowMenuItem,
  type TabDescriptor,
  type TabKind,
  type TabKindId,
} from "@/workspace"

/** Kinds that list themselves in the library, in display order. */
export const LIBRARY_KINDS: readonly TabKind[] = renderers()
  .filter((k) => k.explorer)
  .sort((a, b) => a.explorer!.order - b.explorer!.order)

export interface KindList {
  kind: TabKindId
  items?: readonly unknown[]
  total?: number
  unavailable?: boolean
  groupSource?: unknown
}

export interface LibraryInput {
  projectId: string
  lists: readonly KindList[]
  /** Case-insensitive substring of a row's label. */
  query: string
  /** The kinds to show; none selected shows all. */
  kinds: readonly TabKindId[]
  canEdit: boolean
  open(desc: TabDescriptor): void
  startRename(renaming: Renaming): void
  queryClient: QueryClient
  /** Attention labels of the flagged sections, by tab key. */
  unseen: Readonly<Record<string, readonly string[]>>
}

export interface LibraryRow {
  key: string
  desc: TabDescriptor
  /** The kind's own id for the row, as renaming addresses it. */
  id: string
  kind: TabKindId
  label: string
  icon: ReactNode
  note?: string
  detail?: ReactNode
  title?: string
  trailing?: ReactNode
  status?: ExplorerRowSpec["status"]
  attention: boolean
  /** Attention labels of this row's tab, one per flagged section. */
  unseen: readonly string[]
  menu: RowMenuItem[]
}

export interface LibraryGroup {
  id: string
  label: string
  note?: string
  title?: string
  /** A foldable group renders a header that folds its rows; others render a plain heading. */
  foldable: boolean
  /** Whether the group starts folded. A search starts every group open. */
  defaultFolded: boolean
  icon?: ReactNode
  /** The header's right-click menu. */
  menu: RowMenuItem[]
  /** The group or one of its rows wants the user's eye. */
  attention: boolean
  rows: LibraryRow[]
  /** Minor rows that fold under "N more". */
  more: LibraryRow[]
}

export interface LibrarySection {
  kind: TabKindId
  label: string
  count: number
  body:
    | { state: "empty"; message: string; action?: { label: string; run(): void } }
    | { state: "loading" }
    | { state: "rows"; loose: LibraryRow[]; groups: LibraryGroup[] }
}

const NO_LABELS: readonly string[] = []

export function buildLibrary(input: LibraryInput): LibrarySection[] {
  const ctx: ExplorerCtx = {
    projectId: input.projectId,
    canEdit: input.canEdit,
    open: input.open,
    startRename: input.startRename,
    queryClient: input.queryClient,
  }
  const needle = input.query.trim().toLowerCase()
  const searching = needle !== ""

  return LIBRARY_KINDS.flatMap((kind) => {
    const id = kind.id as TabKindId
    if (input.kinds.length > 0 && !input.kinds.includes(id)) return []
    const list = input.lists.find((l) => l.kind === id)
    if (list?.unavailable) return []
    const explorer = kind.explorer!
    const items = list?.items

    const rows = (items ?? []).map((item) => {
      const spec = explorer.rowOf(item, input.projectId)
      const key = tabKey(spec.desc)
      const row: LibraryRow = {
        key,
        desc: spec.desc,
        id: kindOf(spec.desc).key(spec.desc),
        kind: id,
        label: spec.label,
        icon: spec.icon,
        note: spec.note,
        detail: spec.detail,
        title: spec.title,
        trailing: spec.trailing,
        status: spec.status,
        attention: !!spec.attention,
        unseen: input.unseen[key] ?? NO_LABELS,
        // A row that cannot open offers its menu only once failed, to delete it.
        menu: spec.note && spec.status !== "failed" ? [] : explorer.actions(item, ctx),
      }
      return { row, group: spec.group, minor: !!spec.minor }
    })
    const shown = searching ? rows.filter((r) => r.row.label.toLowerCase().includes(needle)) : rows
    if (searching && shown.length === 0) return []

    // A kind without `groupsOf` lists no groups, so its group ids fall to the orphan headings.
    const specs: ExplorerGroupSpec[] | null = explorer.groupsOf
      ? explorer.groupsOf(items ?? [], list?.groupSource, ctx)
      : []
    const listed = new Set(specs?.map((g) => g.id))
    const orphans = [...new Set(shown.flatMap((r) => r.group ?? []))].filter((g) => !listed.has(g))
    const allSpecs = (specs ?? []).concat(
      orphans.map((g) => ({ id: g, label: g, foldable: false, defaultFolded: false })),
    )

    const byGroup = new Map<string, typeof shown>()
    for (const r of shown) {
      if (r.group === undefined) continue
      const members = byGroup.get(r.group)
      if (members) members.push(r)
      else byGroup.set(r.group, [r])
    }

    const groups: LibraryGroup[] = allSpecs.flatMap((g) => {
      const members = byGroup.get(g.id)
      if (!members) return []
      // A search shows every match, otherwise minor rows fold away while a major one remains.
      const split = !searching && g.foldable && members.some((r) => !r.minor)
      return [
        {
          id: g.id,
          label: g.label,
          note: g.note,
          title: g.title,
          foldable: g.foldable,
          defaultFolded: g.foldable && !searching && g.defaultFolded,
          icon: g.icon,
          menu: g.menu ?? [],
          attention: !!g.attention || members.some((r) => r.row.unseen.length > 0),
          rows: members.filter((r) => !split || !r.minor).map((r) => r.row),
          more: members.filter((r) => split && r.minor).map((r) => r.row),
        },
      ]
    })

    const empty = !searching && items && items.length === 0 && explorer.empty
    return [
      {
        kind: id,
        label: explorer.label,
        count: searching ? shown.length : (list?.total ?? shown.length),
        body: empty
          ? {
              state: "empty" as const,
              message: explorer.empty!,
              action:
                explorer.emptyAction && input.canEdit
                  ? { label: explorer.emptyAction.label, run: () => explorer.emptyAction!.run(ctx) }
                  : undefined,
            }
          : specs === null
            ? { state: "loading" as const }
            : {
                state: "rows" as const,
                loose: shown.filter((r) => r.group === undefined).map((r) => r.row),
                groups,
              },
      },
    ]
  })
}
