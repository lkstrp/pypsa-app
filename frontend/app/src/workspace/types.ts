import type { QueryClient } from "@tanstack/react-query"
import type { ComponentType, ReactNode } from "react"
import type { FieldCodec } from "./field-codecs"
import type { Renaming } from "./rename"
import type { FieldName, ScratchSection, TabDescriptor } from "./kinds"

/** One URL-carried per-tab value. */
export interface FieldDef<T = unknown> {
  name: string
  default: T
  codec: FieldCodec<T>
}

/** A section's store-only state: its starting value and how a persisted value is rebuilt, null dropping the slot. */
export interface ScratchDef<T extends Record<string, unknown>> {
  initial: T
  parse(raw: unknown): T | null
}

/** One section a tab kind offers, with the fields it owns and the component filling the pane while it's active. */
export interface SectionDef<
  E = unknown,
  S extends Record<string, unknown> = Record<string, unknown>,
> {
  id: string
  label: string
  /** Label of the dot flagging new off-screen content in this section, absent if it never flags. */
  unseenLabel?: string
  fields: readonly FieldDef[]
  /** Absent for a section with no store-only state, which then gets no slot. */
  scratch?: ScratchDef<S>
  component: ComponentType<{ entity: E }>
}

/** One section of a tab's inspector, a column or, on a phone, a sheet. */
interface InspectorSectionDef<D = unknown> {
  id: string
  label: string
  /**
   * Bivariant in `D`, like a method, so a kind stays assignable to `TabKind<TabDescriptor>`.
   * `onJump` closes what covers the content, for a section that scrolls it.
   */
  component: {
    bivarianceHack(props: { desc: D; onJump?: () => void }): ReactNode
  }["bivarianceHack"]
}

/** One palette action of the focused tab. */
interface TabAction {
  id: string
  label: string
  icon: ComponentType<{ className?: string }>
  destructive?: boolean
  run(): void
}

/** Which project an artifact belongs to, as its own endpoint says. A 404 throws to the tab boundary. */
interface Owner {
  projectId: string | undefined
}

export interface RowMenuItem {
  label: string
  icon: ComponentType<{ className?: string }>
  destructive?: boolean
  onSelect: () => void
}

/** What a kind's explorer actions may use. `open` is the shell's door: kinds import this module as types only. */
export interface ExplorerCtx {
  projectId: string
  canEdit: boolean
  open(desc: TabDescriptor): void
  /** Put a tab title or explorer row into inline rename. */
  startRename(renaming: Renaming): void
  /** The app's client, for actions that write the cache. */
  queryClient: QueryClient
}

/** One kind's list for the active project. `unavailable` hides the category (runs off). */
interface ExplorerList<T, S = undefined> {
  items?: readonly T[]
  /** How many there are, when `items` holds only the fetched page. */
  total?: number
  unavailable?: boolean
  /** Extra data `groupsOf` builds its groups from. */
  groupSource?: S
}

/** One group of rows in a kind's explorer section. */
export interface ExplorerGroupSpec {
  id: string
  label: string
  /** A foldable group renders a header that folds its rows; others render a plain heading. */
  foldable: boolean
  defaultFolded: boolean
  note?: string
  title?: string
  icon?: ReactNode
  menu?: RowMenuItem[]
  attention?: boolean
}

export interface ExplorerRowSpec {
  desc: TabDescriptor
  label: string
  icon: ReactNode
  /** The status glyph on the row. */
  status?: "running" | "queued" | "failed"
  /** Subtitle of a row that cannot open. */
  note?: string
  /** A second line on a row that can open. */
  detail?: ReactNode
  /** Tooltip of the row; defaults to the label. */
  title?: string
  /** A group id, see `ExplorerKind.groupsOf`. */
  group?: string
  /** Folds under "N more" inside a foldable group. */
  minor?: boolean
  attention?: boolean
  trailing?: ReactNode
}

/** What a kind's tab actions may use: the explorer's door and the tab's row when loaded. */
export type TabActionCtx<T = unknown> = ExplorerCtx & { item: T | undefined }

/** How a kind lists itself in the explorer and the palette. */
export interface ExplorerKind<T, S = undefined> {
  label: string
  order: number
  empty?: string
  /** Shown beside `empty` as a link-style button; editors only. */
  emptyAction?: { label: string; run(ctx: ExplorerCtx): void }
  useList(projectId: string | undefined): ExplorerList<T, S>
  /** Ordered group specs for the rows; null while they cannot be built yet. */
  groupsOf?(
    items: readonly T[],
    source: S | undefined,
    ctx: ExplorerCtx,
  ): ExplorerGroupSpec[] | null
  rowOf(item: T, projectId: string): ExplorerRowSpec
  actions(item: T, ctx: ExplorerCtx): RowMenuItem[]
  categoryActions(ctx: ExplorerCtx): RowMenuItem[]
  /** Commit an inline rename of a row. Present means the row can be renamed. */
  rename?(item: T, name: string, ctx: ExplorerCtx): void
}

/**
 * Who owns a surface. Reserved: nothing reads it yet. A descriptor without
 * `owner` is an entity surface.
 */
type SurfaceOwner = { type: "entity" } | { type: "conversation"; sessionId: string }

/** A named spot inside a surface that a link can point at. Reserved: nothing reads it yet. */
interface SurfaceAnchor {
  id: string
  label?: string
}

/** The descriptor shape the renderer contract expects. */
interface SurfaceDescriptor {
  kind: string
  owner?: SurfaceOwner
}

/** Everything the workspace engine needs to know about one kind of tab. */
export interface TabKind<
  D extends SurfaceDescriptor = SurfaceDescriptor,
  E = unknown,
  T = unknown,
  S = unknown,
> {
  id: D["kind"]
  segment: string
  isDescriptor(v: unknown): v is D
  /** Identity inside the tab key. */
  key(desc: D): string
  /** The URL after the segment. */
  encodeId(desc: D): string
  decodeId(raw: string, projectId: string): D | null
  fields: readonly FieldDef[]
  /** Each section owns its fields. */
  sections: readonly SectionDef<E>[]
  /** Undefined only when the default depends on an entity the caller does not have. */
  defaultSection(entity: E | undefined): string | undefined
  content: ComponentType
  /** A tab of this kind opens next to what the user is reading, see `openBeside`. */
  opensBeside?: true
  /** Sections of the inspector. Empty means the kind has no inspector and no button. */
  inspector: readonly InspectorSectionDef<D>[]
  /** The tab's palette actions. */
  actions?(desc: D, ctx: TabActionCtx<T>): readonly TabAction[]
  Icon: ComponentType<{ className?: string }>
  /** The singular noun of a kind without an explorer list. */
  noun?: string
  useName(desc: D): string | undefined
  /** The artifact's owning project. Unknown while loading. */
  useOwner(desc: D): Owner
  /**
   * The inline-rename committer for the tab's artifact, or null when it cannot be
   * renamed (not loaded, or the user may not edit). A hook: called for every tab.
   */
  useRename?(desc: D): ((name: string) => void) | null
  Glyph?: ComponentType<{ desc: D }>
  /** Mounted once per open tab, even inactive, to feed the attention store. */
  Watch?: ComponentType<{ desc: D }>
  explorer?: ExplorerKind<T, S>
  references: boolean
  /** Reserved: addressable anchors inside the surface. */
  anchors?(desc: D): readonly SurfaceAnchor[]
  /** Reserved: browser-only view state of the surface, as a `[state, setState]` hook. */
  useViewState?(desc: D): [unknown, (state: unknown) => void]
}

/** A scratch write: a partial object merged into the slot, or a function of the slot as it is at call time. */
export type ScratchPatch<T = Record<string, unknown>> =
  | Partial<T>
  | ((current: Partial<T>) => Partial<T>)

/** Per-tab state: `fields` mirror the URL (absent means the default), `scratch` lives only in the store, one slot per section id. */
export interface TabState {
  fields: Partial<Record<FieldName, string>>
  scratch: Partial<Record<ScratchSection, unknown>>
  /** Whether the tab's inspector column is open. Absent means closed. */
  inspector?: true
}

export interface TabEntry {
  key: string
  desc: TabDescriptor
  state: TabState
}
