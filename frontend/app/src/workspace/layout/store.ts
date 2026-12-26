/**
 * The workspace stage's state: per project a layout with undo history, the group
 * last interacted with, and per-surface view state. Every action acts on the active project.
 */
import { useMemo } from "react"
import { create } from "zustand"
import { persist } from "zustand/middleware"
import { persisted } from "@/lib/persisted"
import { removeString } from "@/lib/storage"
import { normalizeField, type FieldPatch } from "../codec"
import { kindOf, type FieldName, type ScratchSection, type TabDescriptor } from "../kinds"
import { rendererOf } from "../registry"
import type { ScratchPatch, TabState } from "../types"
import { carryTabs, restoreSections, tabDiff, type SectionSwitch } from "./assistant"
import * as H from "./history"
import * as M from "./model"
import {
  DEFAULT_FRAME,
  parseStoredWorkspace,
  type FrameState,
  type StoredProject,
} from "./persistence"

export const LAYOUT_STORAGE_KEY = "pypsa-layout"
/** The old two-group workspace key, deleted on load. */
export const LEGACY_STORAGE_KEY = "pypsa-workspace"

export interface ProjectSlice {
  history: H.History<M.Layout>
  /** The group last interacted with, the default target. Always a group of the present layout, or null. */
  focusedGroupId: string | null
  /** Per surface key (`refKey`), the fields and scratch of a tab. Kept across move, new group and undo. */
  viewState: Record<string, TabState>
  /** Surfaces holding work that exists only in memory, by surface key. Not persisted. */
  dirty: Record<string, true>
  /** Recently opened or activated surfaces, newest first, at most `RECENT_CAP`. */
  recent: M.SurfaceRef[]
  /** The layout as it was before the cap folded it, until it fits again or is edited. Not persisted. */
  beforeFold: M.Layout | null
}

interface LayoutStore {
  projects: Record<string, ProjectSlice>
  /** The project whose workspace is mounted. Every action below is a no-op while null. */
  activeProjectId: string | null
  setActiveProject: (projectId: string | null) => void
  removeProject: (projectId: string) => void

  /**
   * Open a surface (activate it where it is when already on the stage) in `groupId`, else
   * the focused group, optionally seeding its view fields. A `background` open
   * adds the tab without activating it and leaves an open surface alone. An `index`
   * places the tab at that position in `groupId`, in the same undo step as the open.
   */
  open: (
    desc: TabDescriptor,
    opts?: {
      groupId?: string
      fields?: FieldPatch
      background?: boolean
      index?: number
    },
  ) => void
  close: (ref: M.SurfaceRef) => void
  /** Close the other unpinned tabs of the surface's group. */
  closeOthers: (ref: M.SurfaceRef) => void
  /** Close the group's unpinned tabs the assistant placed, as one undo step. */
  closeAssistantTabs: (groupId: string) => void
  /** Not an undo step. */
  activate: (ref: M.SurfaceRef) => void
  move: (ref: M.SurfaceRef, groupId: string, index: number) => void
  /**
   * Put a surface (moved when on the stage, else opened) in a new group beside group `of`, or
   * at the row's edge when `of` is null. Refused at `frame.maxGroups`, and when `desc` belongs
   * to another project.
   */
  newGroup: (ref: M.SurfaceRef, side: M.Side, of: string | null, desc?: TabDescriptor) => void
  /** One whole percent per group, left to right. */
  resize: (sizes: number[]) => void
  pin: (ref: M.SurfaceRef, pinned: boolean) => void
  /** Replace the whole layout, as a link does. The previous layout lands on the undo stack. Returns false without an active project. */
  applyLink: (next: M.Layout) => boolean
  /**
   * Replace a project's whole layout with one the assistant reconciled, with no dirty check
   * and no state entry, and mark the turn in the history. Leaves `focusedGroupId` alone.
   */
  applyAssistant: (projectId: string, next: M.Layout, turn: H.TurnRef) => void
  /** Mark an agent turn in a project's history without changing the layout. */
  markTurn: (projectId: string, turn: H.TurnRef) => void
  /** Drop a turn's mark and replace the present with the layout the revert computed. */
  revertAssistantTurn: (
    projectId: string,
    messageId: string,
    next: M.Layout,
    switches: SectionSwitch[],
  ) => void
  /**
   * Drop a turn's mark, stripping what the revert to `next` closes from the later undo steps,
   * and leave the present for a revert that waits on the discard dialog.
   */
  dropAssistantTurn: (projectId: string, messageId: string, next: M.Layout) => void
  /**
   * Turn a turn's mark into a plain undo step back to `revert` of the layout right after the
   * turn, for a turn the server refused to undo.
   */
  demoteAssistantTurn: (
    projectId: string,
    messageId: string,
    revert: (layout: M.Layout) => M.Layout,
    switches: SectionSwitch[],
  ) => void
  undo: () => void
  redo: () => void
  /** Make a group the default target. */
  focusGroup: (groupId: string) => void
  /** The layout folds to a lower cap and comes back under a higher one, both as a replace. */
  setMaxGroups: (n: 1 | 2 | 3) => void

  /** Patch a surface's view fields; null, empty and default values clear the field. */
  setFields: (ref: M.SurfaceRef, patch: FieldPatch) => void
  /** Merge a patch (object or updater) into one scratch slot of a surface. */
  setScratch: (ref: M.SurfaceRef, section: ScratchSection, patch: ScratchPatch) => void
  /** Open or close a surface's inspector column. Not an undo step. */
  setInspector: (ref: M.SurfaceRef, open: boolean) => void
  /** Dirty marks name their project: a save can settle after a switch to another one. */
  markDirty: (projectId: string, ref: M.SurfaceRef) => void
  clearDirty: (projectId: string, ref: M.SurfaceRef) => void

  /** Panel sizes, chatHidden, the mobile view and the group cap. Only sizes and chatHidden persist. */
  frame: FrameState
  /** Flip the mobile view between stage and assistant. The desktop column is always there. */
  toggleChat: () => void
  showChat: () => void
  /** Collapse or restore the desktop chat column. */
  setChatHidden: (v: boolean) => void
  /** Bring the editor back over the full-frame chat below md. */
  showEditor: () => void
  setSizes: (surface: string, layout: unknown) => void
  /** Whether the frame is in chat-only mode. Mirrored from the shell, never persisted. */
  chatOnly: boolean
  setChatOnly: (v: boolean) => void
  /** Panels the user opened over the content while the window closes them. Not persisted. */
  floating: Floating
  setFloating: (patch: Partial<Floating>) => void
}

interface Floating {
  chat: boolean
  /** The surface key of the tab whose inspector floats. */
  inspector: string | null
}

/** The surface a descriptor stands for: its kind and the renderer's encoded id. */
export const refOf = (desc: TabDescriptor): M.SurfaceRef => ({
  kind: desc.kind,
  id: kindOf(desc).encodeId(desc),
})

const EMPTY_STATE: TabState = { fields: {}, scratch: {} }
const NOT_FLOATING: Floating = { chat: false, inspector: null }

const sameLayout = (a: M.Layout, b: M.Layout) => a === b || JSON.stringify(a) === JSON.stringify(b)

/**
 * The present with a turn's revert to `next` applied, and the history without the turn's
 * mark, whose later undo steps no longer hold the tabs that revert closes.
 */
function dropReverted(
  history: H.History<M.Layout>,
  messageId: string,
  next: M.Layout,
  maxGroups: number,
) {
  const present = history.present
  const applied = M.apply(present, next, maxGroups)
  // Later snapshots lose the tabs the revert closes and gain the ones it reopens.
  const { opened, closed } = tabDiff(present, applied)
  const strip = (layout: M.Layout) => carryTabs(layout, opened, closed)
  return { applied, dropped: H.dropTurn(history, messageId, strip) }
}

const emptySlice = (): ProjectSlice => ({
  history: H.createHistory(M.EMPTY_LAYOUT),
  focusedGroupId: null,
  viewState: {},
  dirty: {},
  recent: [],
  beforeFold: null,
})

const sliceOf = (stored: StoredProject): ProjectSlice => {
  const layout = M.fold(stored.layout, M.MAX_GROUPS)
  return {
    ...emptySlice(),
    history: H.createHistory(layout),
    viewState: stored.viewState,
    recent: stored.recent,
    focusedGroupId: layout.groups[0]?.id ?? null,
  }
}

/** The surfaces a tab shows: the tab itself, and both halves when it is a compare. */
export const shownRefs = (ref: M.SurfaceRef, projectId: string): M.SurfaceRef[] => {
  const desc = ref.kind === "compare" ? descOf(ref, projectId) : null
  return desc?.kind === "compare" ? [ref, refOf(desc.a), refOf(desc.b)] : [ref]
}

/** The live surfaces, whose view state and dirty marks are kept: the open tabs and the halves of an open compare. */
const viewKeys = (layout: M.Layout, projectId: string): Set<string> =>
  new Set(M.listTabs(layout).flatMap((t) => shownRefs(t.ref, projectId).map(M.refKey)))

/**
 * Keep `focusedGroupId` on a group that exists, and drop dirty marks of surfaces no longer on
 * the stage. `target` wins when it exists. Otherwise the focus follows the shown tab of the
 * group that had it in `prev`, since group ids are positions and shift when groups come and go.
 */
function settle(
  slice: ProjectSlice,
  projectId: string,
  opts: { prev?: M.Layout; target?: string | null } = {},
): ProjectSlice {
  const layout = slice.history.present
  const groups = layout.groups
  let focusedGroupId: string | null = null
  if (opts.target && groups.some((g) => g.id === opts.target)) {
    focusedGroupId = opts.target
  } else {
    const was = opts.prev?.groups.findIndex((g) => g.id === slice.focusedGroupId) ?? -1
    const shown = was >= 0 ? opts.prev!.groups[was] : undefined
    const ref = shown?.tabs[shown.active]?.ref
    const followed = ref && M.findTabGroup(layout, ref)
    if (followed) focusedGroupId = followed.id
    else if (was >= 0) focusedGroupId = groups[Math.min(was, groups.length - 1)]?.id ?? null
    else if (groups.some((g) => g.id === slice.focusedGroupId))
      focusedGroupId = slice.focusedGroupId
    else focusedGroupId = groups[0]?.id ?? null
  }
  let dirty = slice.dirty
  if (Object.keys(dirty).length > 0) {
    const open = viewKeys(layout, projectId)
    const kept = Object.entries(dirty).filter(([k]) => open.has(k))
    if (kept.length !== Object.keys(dirty).length) dirty = Object.fromEntries(kept) as typeof dirty
  }
  return focusedGroupId === slice.focusedGroupId && dirty === slice.dirty
    ? slice
    : { ...slice, focusedGroupId, dirty }
}

/** The slice folded or restored to fit `max` groups, as a replace that leaves the undo stack alone. */
function fitSlice(slice: ProjectSlice, projectId: string, max: number): ProjectSlice {
  const present = slice.history.present
  let beforeFold = slice.beforeFold
  let next = M.fold(present, max)
  if (next !== present) {
    beforeFold ??= present
    // The focused tab stays shown, so the focus follows it through the fold and back.
    const focused = M.findGroup(present, slice.focusedGroupId ?? "")
    if (focused) next = M.activate(next, focused.tabs[focused.active].ref)
  } else if (beforeFold && max > present.groups.length) {
    // What was activated while folded stays shown.
    const show = (layout: M.Layout) =>
      present.groups.reduce((l, g) => M.activate(l, g.tabs[g.active].ref), layout)
    const whole = show(beforeFold)
    next = show(M.fold(whole, max))
    beforeFold = whole.groups.length > max ? whole : null
  } else {
    return slice
  }
  return settle({ ...slice, beforeFold, history: H.replace(slice.history, next) }, projectId, {
    prev: present,
  })
}

/**
 * Apply a patch to stored fields: null, empty and default values delete the key. A patch that
 * moves the stored section without naming an item drops the item, which belonged to the old one.
 */
function applyFields(desc: TabDescriptor, fields: TabState["fields"], patch: FieldPatch) {
  const kind = kindOf(desc)
  const next = { ...fields }
  for (const [name, value] of Object.entries(patch) as [FieldName, string | null | undefined][]) {
    if (value === undefined) continue
    const stored = normalizeField(kind, name, value)
    if (stored === undefined) delete next[name]
    else next[name] = stored
  }
  if (patch.item === undefined && next.section !== fields.section) delete next.item
  return next
}

/** The descriptor a surface ref decodes to in a project, null for a placeholder. */
export const descOf = (ref: M.SurfaceRef, projectId: string): TabDescriptor | null =>
  (rendererOf(ref.kind)?.decodeId(ref.id, projectId) as TabDescriptor | null | undefined) ?? null

type Stored = {
  projects: Record<string, StoredProject>
  frame: Pick<FrameState, "sizes" | "chatHidden">
}

const persistOptions = persisted<LayoutStore, Stored>(
  LAYOUT_STORAGE_KEY,
  (raw) => {
    const parsed = parseStoredWorkspace(raw)
    return {
      projects: Object.fromEntries(
        Object.entries(parsed.projects).map(([id, p]) => [id, sliceOf(p)]),
      ),
      // Hydration runs at store creation, so the default mobileView is the live one and is never written.
      frame: { ...DEFAULT_FRAME, ...parsed.frame },
    }
  },
  (s) => ({
    projects: Object.fromEntries(
      Object.entries(s.projects).map(([id, p]) => {
        const layout = p.history.present
        const open = viewKeys(layout, id)
        const viewState = Object.fromEntries(
          Object.entries(p.viewState).filter(([k]) => open.has(k)),
        )
        return [id, { layout, viewState, recent: p.recent }]
      }),
    ),
    frame: { sizes: s.frame.sizes, chatHidden: s.frame.chatHidden },
  }),
)

/** The persisted form of a stored blob, rebuilt into slices. */
export function parseStored(raw: unknown) {
  const parsed = persistOptions.merge!(raw, useLayoutStore.getInitialState()) as LayoutStore
  return { projects: parsed.projects, frame: parsed.frame }
}

/** Delete the old store's key. Its groups are not migrated. */
export function dropLegacyWorkspace(): void {
  removeString(LEGACY_STORAGE_KEY)
}

/** All of a layout but which tab each group shows. */
const arrangement = (l: M.Layout) => JSON.stringify(l.groups.map((g) => [g.tabs, g.size]))

/** A remembered fold is stale once the tabs or groups are edited. */
function forgetFold(prev: ProjectSlice, next: ProjectSlice): ProjectSlice {
  const [was, now] = [prev.history.present, next.history.present]
  if (!next.beforeFold || was === now || arrangement(was) === arrangement(now)) return next
  return { ...next, beforeFold: null }
}

/** `fn` over the project's slice. Returning the same slice is a no-op. */
function withSlice(
  s: LayoutStore,
  id: string,
  fn: (slice: ProjectSlice, projectId: string) => ProjectSlice,
): LayoutStore | Partial<LayoutStore> {
  const slice = s.projects[id] ?? emptySlice()
  const next = fn(slice, id)
  return next === slice ? s : { projects: { ...s.projects, [id]: forgetFold(slice, next) } }
}

export const useLayoutStore = create<LayoutStore>()(
  persist((set) => {
    /** Run `fn` on the active project's slice. Returning the same slice is a no-op. */
    const onActive = (fn: (slice: ProjectSlice, projectId: string) => ProjectSlice) =>
      set((s) => (s.activeProjectId ? withSlice(s, s.activeProjectId, fn) : s))
    /** Run `fn` on one project's slice, active or not. */
    const onProject = (projectId: string, fn: (slice: ProjectSlice) => ProjectSlice) =>
      set((s) => withSlice(s, projectId, fn))

    /** Runs a model operation, adding an undo step only when the result differs structurally. */
    const run = (
      op: (layout: M.Layout) => M.Layout,
      opts: {
        undoable?: boolean
        target?: (next: M.Layout) => string | undefined | null
      } = {},
    ) =>
      onActive((slice, projectId) => {
        const present = slice.history.present
        const next = op(present)
        const changed = !sameLayout(next, present)
        const history = !changed
          ? slice.history
          : opts.undoable === false
            ? H.replace(slice.history, next)
            : H.commit(slice.history, next)
        const target = opts.target?.(changed ? next : present)
        return settle(history === slice.history ? slice : { ...slice, history }, projectId, {
          prev: present,
          target,
        })
      })

    /** Move a surface that is on the stage to the head of the recents. */
    const remember = (ref: M.SurfaceRef) =>
      onActive((slice) => {
        if (!M.findTabGroup(slice.history.present, ref)) return slice
        const key = M.refKey(ref)
        if (slice.recent[0] && M.refKey(slice.recent[0]) === key) return slice
        const recent = [ref, ...slice.recent.filter((r) => M.refKey(r) !== key)]
        return { ...slice, recent: recent.slice(0, M.RECENT_CAP) }
      })
    /** A surface opened behind the mobile full-frame chat must not stay hidden. */
    const showEditor = () =>
      set((s) =>
        s.frame.mobileView === "editor" ? s : { frame: { ...s.frame, mobileView: "editor" } },
      )

    const groupOf = (ref: M.SurfaceRef) => (l: M.Layout) => M.findTabGroup(l, ref)?.id
    const maxGroups = (): number => useLayoutStore.getState().frame.maxGroups

    /**
     * The history step `history` went to, folded to the cap when the past or future held more
     * groups, with the sections of `switches` restored.
     */
    const undoRedo = (
      slice: ProjectSlice,
      projectId: string,
      history: H.History<M.Layout>,
      switches: SectionSwitch[],
    ): ProjectSlice => {
      const max = maxGroups()
      const folded = M.fold(history.present, max)
      const moved = {
        ...slice,
        // Two steps can fold to the same layout, which `forgetFold` cannot tell apart.
        beforeFold: history === slice.history ? slice.beforeFold : null,
        history: folded === history.present ? history : H.replace(history, folded),
      }
      const settled = settle(moved, projectId, { prev: slice.history.present })
      return switches.length
        ? {
            ...settled,
            viewState: restoreSections(settled.viewState, switches),
          }
        : settled
    }

    return {
      projects: {},
      activeProjectId: null,
      frame: DEFAULT_FRAME,
      floating: NOT_FLOATING,

      setActiveProject: (projectId) =>
        set((s) => {
          if (s.activeProjectId === projectId) return s
          if (!projectId) return { activeProjectId: null, floating: NOT_FLOATING }
          const known = s.projects[projectId]
          // A project parked under another cap folds or comes back on entry.
          const slice = known ? fitSlice(known, projectId, s.frame.maxGroups) : emptySlice()
          return {
            projects: { ...s.projects, [projectId]: slice },
            activeProjectId: projectId,
            floating: NOT_FLOATING,
          }
        }),
      removeProject: (projectId) =>
        set((s) => {
          if (!s.projects[projectId]) return s
          const { [projectId]: _, ...projects } = s.projects
          return { projects }
        }),

      open: (desc, opts) => {
        const id = useLayoutStore.getState().activeProjectId
        if (!id || desc.projectId !== id) return
        const ref = refOf(desc)
        const slice = useLayoutStore.getState().projects[id]
        const present = slice?.history.present ?? M.EMPTY_LAYOUT
        const isOpen = !!M.findTabGroup(present, ref)
        // A background open leaves a surface that is already open alone.
        if (opts?.background && isOpen) return
        const groupId = opts?.groupId ?? slice?.focusedGroupId ?? undefined
        run(
          (l) => {
            const opened = M.open(l, ref, groupId)
            const next =
              opts?.index !== undefined && opts.groupId
                ? M.moveTab(opened, ref, opts.groupId, opts.index)
                : opened
            if (!opts?.background) return next
            const before = (groupId && M.findGroup(l, groupId)) || l.groups[0]
            const shown = before?.tabs[before.active]
            return shown ? M.activate(next, shown.ref) : next
          },
          {
            // An already open surface is only activated.
            undoable: !isOpen || opts?.index !== undefined,
            target: opts?.background ? undefined : groupOf(ref),
          },
        )
        // A surface opened behind the mobile assistant must not stay hidden.
        if (!opts?.background) {
          showEditor()
          remember(ref)
        }
        if (opts?.fields) {
          onActive((slice) => {
            const key = M.refKey(ref)
            const state = slice.viewState[key] ?? EMPTY_STATE
            const fields = applyFields(desc, state.fields, opts.fields!)
            return {
              ...slice,
              viewState: { ...slice.viewState, [key]: { ...state, fields } },
            }
          })
        }
      },
      close: (ref) => run((l) => M.close(l, ref)),
      closeOthers: (ref) =>
        run(
          (l) => {
            const group = M.findTabGroup(l, ref)
            if (!group) return l
            const keep = M.refKey(ref)
            let next = l
            for (const t of group.tabs) {
              if (!t.pinned && M.refKey(t.ref) !== keep) next = M.close(next, t.ref)
            }
            return M.activate(next, ref)
          },
          { target: groupOf(ref) },
        ),
      closeAssistantTabs: (groupId) =>
        run((l) => {
          const group = M.findGroup(l, groupId)
          if (!group) return l
          return group.tabs.reduce(
            (next, t) => (t.byAssistant && !t.pinned ? M.close(next, t.ref) : next),
            l,
          )
        }),
      activate: (ref) => {
        run((l) => M.activate(l, ref), {
          undoable: false,
          target: groupOf(ref),
        })
        remember(ref)
      },
      move: (ref, groupId, index) =>
        run((l) => M.moveTab(l, ref, groupId, index), {
          // By the tab's group in the result: emptying its source renumbers the ids.
          target: groupOf(ref),
        }),
      newGroup: (ref, side, of, desc) => {
        const state = useLayoutStore.getState()
        const id = state.activeProjectId
        if (!id || (desc && desc.projectId !== id)) return
        run((l) => M.newGroup(l, ref, { side, of, max: state.frame.maxGroups }), {
          target: groupOf(ref),
        })
        const now = useLayoutStore.getState()
        if (M.findTabGroup(activeSlice(now)?.history.present ?? M.EMPTY_LAYOUT, ref)) {
          showEditor()
          remember(ref)
        }
      },
      resize: (sizes) => run((l) => M.resize(l, sizes)),
      pin: (ref, pinned) => run((l) => M.pin(l, ref, pinned), { target: groupOf(ref) }),
      applyLink: (next) => {
        const s = useLayoutStore.getState()
        if (!activeSlice(s)) return false
        // The browser-only tab flags of the present layout carry over.
        run((l) => M.apply(l, next, maxGroups()))
        return true
      },
      applyAssistant: (projectId, next, turn) =>
        onProject(projectId, (slice) => {
          const present = slice.history.present
          const applied = M.apply(present, next, maxGroups())
          const replaced = sameLayout(applied, present)
            ? slice.history
            : H.replace(slice.history, applied)
          // A step landing after a user step carries its tabs onto the snapshots after the mark.
          const { opened, closed } = tabDiff(present, applied)
          const carried =
            opened.length + closed.length === 0
              ? replaced
              : H.mapAfterTurn(replaced, turn.messageId, (l) => carryTabs(l, opened, closed))
          const history = H.markTurn(carried, turn)
          return settle({ ...slice, history }, projectId, { prev: present })
        }),
      markTurn: (projectId, turn) =>
        onProject(projectId, (slice) => {
          const history = H.markTurn(slice.history, turn)
          return history === slice.history ? slice : { ...slice, history }
        }),
      revertAssistantTurn: (projectId, messageId, next, switches) =>
        onProject(projectId, (slice) => {
          const present = slice.history.present
          const { applied, dropped } = dropReverted(slice.history, messageId, next, maxGroups())
          const history = sameLayout(applied, present) ? dropped : H.replace(dropped, applied)
          const viewState = restoreSections(slice.viewState, switches)
          return settle({ ...slice, history, viewState }, projectId, {
            prev: present,
          })
        }),
      dropAssistantTurn: (projectId, messageId, next) =>
        onProject(projectId, (slice) => {
          const { dropped } = dropReverted(slice.history, messageId, next, maxGroups())
          return dropped === slice.history ? slice : { ...slice, history: dropped }
        }),
      demoteAssistantTurn: (projectId, messageId, revert, switches) =>
        onProject(projectId, (slice) => {
          const history = H.demoteTurn(slice.history, messageId, revert, switches)
          return history === slice.history ? slice : { ...slice, history }
        }),
      undo: () =>
        onActive((slice, id) =>
          undoRedo(slice, id, H.undo(slice.history), H.topSwitches(slice.history)),
        ),
      redo: () =>
        onActive((slice, id) =>
          undoRedo(slice, id, H.redo(slice.history), H.nextSwitches(slice.history)),
        ),
      focusGroup: (groupId) =>
        onActive((slice) => {
          if (!M.findGroup(slice.history.present, groupId) || slice.focusedGroupId === groupId)
            return slice
          return { ...slice, focusedGroupId: groupId }
        }),
      setMaxGroups: (n) =>
        set((s) => {
          const frame = s.frame.maxGroups === n ? s.frame : { ...s.frame, maxGroups: n }
          const id = s.activeProjectId
          const slice = activeSlice(s)
          // Not through `withSlice`, which would forget what a fold just remembered.
          const fitted = id && slice ? fitSlice(slice, id, n) : slice
          if (frame === s.frame && fitted === slice) return s
          return fitted === slice
            ? { frame }
            : { frame, projects: { ...s.projects, [id!]: fitted! } }
        }),

      setFields: (ref, patch) =>
        onActive((slice, projectId) => {
          const desc = descOf(ref, projectId)
          if (!desc) return slice
          const key = M.refKey(ref)
          const state = slice.viewState[key] ?? EMPTY_STATE
          const fields = applyFields(desc, state.fields, patch)
          return {
            ...slice,
            viewState: { ...slice.viewState, [key]: { ...state, fields } },
          }
        }),
      setScratch: (ref, section, patch) =>
        onActive((slice) => {
          const key = M.refKey(ref)
          const state = slice.viewState[key] ?? EMPTY_STATE
          const current = (state.scratch[section] as Record<string, unknown> | undefined) ?? {}
          const next = typeof patch === "function" ? patch(current) : patch
          const scratch = {
            ...state.scratch,
            [section]: { ...current, ...next },
          }
          return {
            ...slice,
            viewState: { ...slice.viewState, [key]: { ...state, scratch } },
          }
        }),
      setInspector: (ref, open) =>
        onActive((slice) => {
          const key = M.refKey(ref)
          const state = slice.viewState[key] ?? EMPTY_STATE
          if (!!state.inspector === open) return slice
          const { inspector: _, ...rest } = state
          return {
            ...slice,
            viewState: {
              ...slice.viewState,
              [key]: open ? { ...rest, inspector: true } : rest,
            },
          }
        }),
      markDirty: (projectId, ref) =>
        onProject(projectId, (slice) => {
          const key = M.refKey(ref)
          if (slice.dirty[key] || !viewKeys(slice.history.present, projectId).has(key)) return slice
          return { ...slice, dirty: { ...slice.dirty, [key]: true } }
        }),
      clearDirty: (projectId, ref) =>
        onProject(projectId, (slice) => {
          const key = M.refKey(ref)
          if (!slice.dirty[key]) return slice
          const { [key]: _, ...dirty } = slice.dirty
          return { ...slice, dirty }
        }),

      toggleChat: () =>
        set((s) => ({
          frame: {
            ...s.frame,
            mobileView: s.frame.mobileView === "chat" ? "editor" : "chat",
          },
        })),
      showChat: () =>
        set((s) => ({
          frame: { ...s.frame, mobileView: "chat", chatHidden: false },
        })),
      setChatHidden: (v) =>
        set((s) => (s.frame.chatHidden === v ? s : { frame: { ...s.frame, chatHidden: v } })),
      showEditor,
      setSizes: (surface, layout) =>
        set((s) => ({
          frame: { ...s.frame, sizes: { ...s.frame.sizes, [surface]: layout } },
        })),
      chatOnly: false,
      setChatOnly: (v) => set((s) => (s.chatOnly === v ? s : { chatOnly: v })),
      setFloating: (patch) =>
        set((s) => {
          const floating = { ...s.floating, ...patch }
          const same =
            floating.chat === s.floating.chat && floating.inspector === s.floating.inspector
          return same ? s : { floating }
        }),
    }
  }, persistOptions),
)

dropLegacyWorkspace()

/** The active project's slice, undefined while none is active. */
export const activeSlice = (s: Pick<LayoutStore, "projects" | "activeProjectId">) =>
  s.activeProjectId ? s.projects[s.activeProjectId] : undefined

type Roots = Pick<LayoutStore, "projects" | "activeProjectId">

/** The default target group: the one last interacted with, else the first. Undefined without a stage. */
export function focusedGroup(s: Roots): M.Group | undefined {
  const slice = activeSlice(s)
  if (!slice) return undefined
  const layout = slice.history.present
  return (slice.focusedGroupId && M.findGroup(layout, slice.focusedGroupId)) || layout.groups[0]
}

/** Whether the surface's inspector column is open. */
export function inspectorOpen(s: Roots, ref: M.SurfaceRef): boolean {
  return !!activeSlice(s)?.viewState[M.refKey(ref)]?.inspector
}

/** The tab showing in the default target group, or undefined. "Focused" means this. */
export function focusedRef(s: Roots): M.SurfaceRef | undefined {
  const group = focusedGroup(s)
  return group?.tabs[group.active]?.ref
}

/** Whether the active project's stage holds no tab at all. */
export function isStageEmpty(s: Roots): boolean {
  const slice = activeSlice(s)
  return !slice || M.listTabs(slice.history.present).length === 0
}

export const canUndo = (s: Roots): boolean => {
  const slice = activeSlice(s)
  return !!slice && H.canUndo(slice.history)
}

export const canRedo = (s: Roots): boolean => {
  const slice = activeSlice(s)
  return !!slice && H.canRedo(slice.history)
}

const NO_RECENT: M.SurfaceRef[] = []

/** The active project's recently opened surfaces, newest first, skipping refs that no longer decode. */
export function useRecentSurfaces(): TabDescriptor[] {
  const projectId = useLayoutStore((s) => s.activeProjectId)
  const recent = useLayoutStore((s) => activeSlice(s)?.recent ?? NO_RECENT)
  return useMemo(
    () =>
      projectId
        ? recent.flatMap((ref) => {
            const desc = descOf(ref, projectId)
            return desc ? [desc] : []
          })
        : [],
    [projectId, recent],
  )
}
