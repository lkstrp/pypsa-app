/**
 * The workspace stage's state: per project a layout with undo history, the pane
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
import * as H from "./history"
import * as M from "./model"
import type { PlaceOp } from "../stage/resolve-drop"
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
  /** The pane last interacted with, the default target. Always a pane of the present layout, or null. */
  lastPaneId: string | null
  /** Per surface key (`refKey`), the fields and scratch of a tab. Kept across move, split and undo. */
  viewState: Record<string, TabState>
  /** Surfaces holding work that exists only in memory, by surface key. Not persisted. */
  dirty: Record<string, true>
  /** Recently opened or activated surfaces, newest first, at most `RECENT_CAP`. */
  recent: M.SurfaceRef[]
}

interface LayoutStore {
  projects: Record<string, ProjectSlice>
  /** The project whose workspace is mounted. Every action below is a no-op while null. */
  activeProjectId: string | null
  setActiveProject: (projectId: string | null) => void
  removeProject: (projectId: string) => void

  /**
   * Open a surface (activate it where it is when already on the stage) in `paneId`, else
   * the pane last interacted with, optionally seeding its view fields. A `background` open
   * adds the tab without activating it and leaves an open surface alone.
   */
  open: (
    desc: TabDescriptor,
    opts?: { paneId?: string; fields?: FieldPatch; background?: boolean },
  ) => void
  /** Apply a resolved drop of a library entry as one undo step. */
  place: (desc: TabDescriptor, op: PlaceOp) => void
  /** Show a surface beside the default target pane, activating it where it is. */
  openBeside: (desc: TabDescriptor) => void
  close: (ref: M.SurfaceRef) => void
  /** Close the other unpinned tabs of the surface's pane. */
  closeOthers: (ref: M.SurfaceRef) => void
  /** Close the pane's unpinned tabs the assistant placed, as one undo step. */
  closeAssistantTabs: (paneId: string) => void
  /** Not an undo step. */
  activate: (ref: M.SurfaceRef) => void
  move: (ref: M.SurfaceRef, paneId: string, index: number) => void
  split: (ref: M.SurfaceRef, paneId: string, edge: M.Edge) => void
  insertAtGap: (ref: M.SurfaceRef, splitId: string, index: number) => void
  resize: (splitId: string, sizes: number[]) => void
  pin: (ref: M.SurfaceRef, pinned: boolean) => void
  /** Replace the whole layout, as a link does. The previous layout lands on the undo stack. Returns false when refused. */
  applyLink: (next: M.Layout) => boolean
  /**
   * Replace the whole layout with one the assistant reconciled: one undo step, no dirty
   * check. The tabs' active state is part of the layout, so focus undoes with it.
   */
  applyAssistant: (next: M.Layout) => void
  undo: () => void
  redo: () => void
  /** Make a pane the default target. */
  touchPane: (paneId: string) => void

  /** Patch a surface's view fields; null, empty and default values clear the field. */
  setFields: (ref: M.SurfaceRef, patch: FieldPatch) => void
  /** Merge a patch (object or updater) into one scratch slot of a surface. */
  setScratch: (ref: M.SurfaceRef, section: ScratchSection, patch: ScratchPatch) => void
  /** Dirty marks name their project: a save can settle after a switch to another one. */
  markDirty: (projectId: string, ref: M.SurfaceRef) => void
  clearDirty: (projectId: string, ref: M.SurfaceRef) => void

  /** Panel sizes, chatHidden and the mobile view, of which only sizes and chatHidden persist. */
  frame: FrameState
  /** Flip the mobile view between stage and assistant. The desktop column is always there. */
  toggleChat: () => void
  showChat: () => void
  /** Collapse or restore the desktop chat column. */
  setChatHidden: (v: boolean) => void
  toggleChatHidden: () => void
  /** Bring the editor back over the full-frame chat below md. */
  showEditor: () => void
  setSizes: (surface: string, layout: unknown) => void
  /** Whether the frame is in chat-only mode. Mirrored from the shell, never persisted. */
  chatOnly: boolean
  setChatOnly: (v: boolean) => void
}

/** The surface a descriptor stands for: its kind and the renderer's encoded id. */
export const refOf = (desc: TabDescriptor): M.SurfaceRef => ({
  kind: desc.kind,
  id: kindOf(desc).encodeId(desc),
})

const EMPTY_STATE: TabState = { fields: {}, scratch: {} }

const sameLayout = (a: M.Layout, b: M.Layout) => a === b || JSON.stringify(a) === JSON.stringify(b)

const emptySlice = (): ProjectSlice => ({
  history: H.createHistory(M.EMPTY_LAYOUT),
  lastPaneId: null,
  viewState: {},
  dirty: {},
  recent: [],
})

const sliceOf = (stored: StoredProject): ProjectSlice => ({
  ...emptySlice(),
  history: H.createHistory(stored.layout),
  viewState: stored.viewState,
  recent: stored.recent,
  lastPaneId: M.listPanes(stored.layout)[0]?.id ?? null,
})

const openKeys = (layout: M.Layout): Set<string> =>
  new Set(M.listPanes(layout).flatMap((p) => p.tabs.map((t) => M.refKey(t.ref))))

/** Keep `lastPaneId` on a pane that exists, and drop dirty marks of surfaces no longer on the stage. */
function settle(slice: ProjectSlice, target?: string | null): ProjectSlice {
  const layout = slice.history.present
  const panes = M.listPanes(layout)
  const wanted = target === undefined ? slice.lastPaneId : target
  const lastPaneId = panes.some((p) => p.id === wanted) ? wanted : (panes[0]?.id ?? null)
  let dirty = slice.dirty
  if (Object.keys(dirty).length > 0) {
    const open = openKeys(layout)
    const kept = Object.entries(dirty).filter(([k]) => open.has(k))
    if (kept.length !== Object.keys(dirty).length) dirty = Object.fromEntries(kept) as typeof dirty
  }
  return lastPaneId === slice.lastPaneId && dirty === slice.dirty
    ? slice
    : { ...slice, lastPaneId, dirty }
}

/** Apply a patch to stored fields: null, empty and default values delete the key. */
function applyFields(desc: TabDescriptor, fields: TabState["fields"], patch: FieldPatch) {
  const kind = kindOf(desc)
  const next = { ...fields }
  for (const [name, value] of Object.entries(patch) as [FieldName, string | null | undefined][]) {
    if (value === undefined) continue
    const stored = normalizeField(kind, name, value)
    if (stored === undefined) delete next[name]
    else next[name] = stored
  }
  return next
}

/** The descriptor a surface ref decodes to in a project, null for a placeholder. */
export const descOf = (ref: M.SurfaceRef, projectId: string): TabDescriptor | null =>
  (rendererOf(ref.kind)?.decodeId(ref.id, projectId) as TabDescriptor | null | undefined) ?? null

const setPaneOf = (layout: M.Layout, ref: M.SurfaceRef) => M.findTabPane(layout, ref)?.id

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
        const open = openKeys(layout)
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

/** `fn` over the project's slice. Returning the same slice is a no-op. */
function withSlice(
  s: LayoutStore,
  id: string,
  fn: (slice: ProjectSlice, projectId: string) => ProjectSlice,
): LayoutStore | Partial<LayoutStore> {
  const slice = s.projects[id] ?? emptySlice()
  const next = fn(slice, id)
  return next === slice ? s : { projects: { ...s.projects, [id]: next } }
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
      opts: { undoable?: boolean; target?: (next: M.Layout) => string | undefined | null } = {},
    ) =>
      onActive((slice) => {
        const present = slice.history.present
        const next = op(present)
        const changed = !sameLayout(next, present)
        const history = !changed
          ? slice.history
          : opts.undoable === false
            ? H.replace(slice.history, next)
            : H.commit(slice.history, next)
        const target = opts.target?.(changed ? next : present)
        return settle(
          history === slice.history ? slice : { ...slice, history },
          target ?? undefined,
        )
      })

    /** Move a surface that is on the stage to the head of the recents. */
    const remember = (ref: M.SurfaceRef) =>
      onActive((slice) => {
        if (!M.findTabPane(slice.history.present, ref)) return slice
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

    const paneOf = (ref: M.SurfaceRef) => (l: M.Layout) => setPaneOf(l, ref)

    return {
      projects: {},
      activeProjectId: null,
      frame: DEFAULT_FRAME,

      setActiveProject: (projectId) =>
        set((s) => {
          if (s.activeProjectId === projectId) return s
          if (!projectId) return { activeProjectId: null }
          const projects = s.projects[projectId]
            ? s.projects
            : { ...s.projects, [projectId]: emptySlice() }
          return { projects, activeProjectId: projectId }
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
        const isOpen = !!M.findTabPane(present, ref)
        // A background open leaves a surface that is already open alone.
        if (opts?.background && isOpen) return
        const paneId = opts?.paneId ?? slice?.lastPaneId ?? undefined
        run(
          (l) => {
            const next = M.open(l, ref, paneId)
            if (!opts?.background) return next
            // The target pane keeps showing what it showed, unless it showed nothing.
            const before = (paneId && M.findPane(l, paneId)) || M.listPanes(l)[0]
            const shown = before?.tabs[before.active]
            return shown ? M.activate(next, shown.ref) : next
          },
          {
            // An already open surface is only activated.
            undoable: !isOpen,
            target: opts?.background ? undefined : paneOf(ref),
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
            return { ...slice, viewState: { ...slice.viewState, [key]: { ...state, fields } } }
          })
        }
      },
      place: (desc, op) => {
        const id = useLayoutStore.getState().activeProjectId
        if (!id || desc.projectId !== id) return
        const ref = refOf(desc)
        run(
          (l) => {
            switch (op.op) {
              case "open": {
                const opened = M.open(l, ref, op.paneId ?? undefined)
                const pane = M.findTabPane(opened, ref)
                return pane && op.paneId ? M.moveTab(opened, ref, pane.id, op.index) : opened
              }
              case "openSplit":
                return M.splitAt(l, ref, op.paneId, op.edge)
              case "openGap":
                return M.insertAtGap(l, ref, op.splitId, op.index)
            }
          },
          { target: paneOf(ref) },
        )
        showEditor()
        remember(ref)
      },
      openBeside: (desc) => {
        const state = useLayoutStore.getState()
        const id = state.activeProjectId
        if (!id || desc.projectId !== id) return
        const ref = refOf(desc)
        const present = activeSlice(state)?.history.present ?? M.EMPTY_LAYOUT
        if (M.findTabPane(present, ref)) {
          state.activate(ref)
          showEditor()
          return
        }
        const target = focusedPane(state)
        run(
          (l) =>
            !target || M.listPanes(l).length >= M.MAX_PANES
              ? M.open(l, ref, target?.id)
              : M.splitAt(l, ref, target.id, "right"),
          { target: paneOf(ref) },
        )
        showEditor()
        remember(ref)
      },
      close: (ref) => run((l) => M.close(l, ref)),
      closeOthers: (ref) =>
        run(
          (l) => {
            const pane = M.findTabPane(l, ref)
            if (!pane) return l
            const keep = M.refKey(ref)
            let next = l
            for (const t of pane.tabs) {
              if (!t.pinned && M.refKey(t.ref) !== keep) next = M.close(next, t.ref)
            }
            return M.activate(next, ref)
          },
          { target: paneOf(ref) },
        ),
      closeAssistantTabs: (paneId) =>
        run((l) => {
          const pane = M.findPane(l, paneId)
          if (!pane) return l
          return pane.tabs.reduce(
            (next, t) => (t.byAssistant && !t.pinned ? M.close(next, t.ref) : next),
            l,
          )
        }),
      activate: (ref) => {
        run((l) => M.activate(l, ref), { undoable: false, target: paneOf(ref) })
        remember(ref)
      },
      move: (ref, paneId, index) =>
        run((l) => M.moveTab(l, ref, paneId, index), { target: () => paneId }),
      split: (ref, paneId, edge) =>
        run((l) => M.splitAt(l, ref, paneId, edge), { target: paneOf(ref) }),
      insertAtGap: (ref, splitId, index) =>
        run((l) => M.insertAtGap(l, ref, splitId, index), { target: paneOf(ref) }),
      resize: (splitId, sizes) => run((l) => M.resize(l, splitId, sizes)),
      pin: (ref, pinned) => run((l) => M.pin(l, ref, pinned), { target: paneOf(ref) }),
      applyLink: (next) => {
        const s = useLayoutStore.getState()
        const present = s.activeProjectId && s.projects[s.activeProjectId]?.history.present
        if (!present) return false
        const applied = M.apply(present, next)
        // `apply` hands back the current layout when it refuses the link.
        if (applied === present && !sameLayout(M.normalize(next), present)) return false
        // A decoded link carries fresh ids; one that only renumbers the present layout changes nothing.
        if (sameLayout(M.reid(applied), M.reid(present))) return true
        run(() => applied)
        return true
      },
      applyAssistant: (next) => run(() => M.normalize(next)),
      undo: () => onActive((slice) => settle({ ...slice, history: H.undo(slice.history) })),
      redo: () => onActive((slice) => settle({ ...slice, history: H.redo(slice.history) })),
      touchPane: (paneId) =>
        onActive((slice) => {
          if (!M.findPane(slice.history.present, paneId) || slice.lastPaneId === paneId)
            return slice
          return { ...slice, lastPaneId: paneId }
        }),

      setFields: (ref, patch) =>
        onActive((slice, projectId) => {
          const desc = descOf(ref, projectId)
          if (!desc) return slice
          const key = M.refKey(ref)
          const state = slice.viewState[key] ?? EMPTY_STATE
          const fields = applyFields(desc, state.fields, patch)
          return { ...slice, viewState: { ...slice.viewState, [key]: { ...state, fields } } }
        }),
      setScratch: (ref, section, patch) =>
        onActive((slice) => {
          const key = M.refKey(ref)
          const state = slice.viewState[key] ?? EMPTY_STATE
          const current = (state.scratch[section] as Record<string, unknown> | undefined) ?? {}
          const next = typeof patch === "function" ? patch(current) : patch
          const scratch = { ...state.scratch, [section]: { ...current, ...next } }
          return { ...slice, viewState: { ...slice.viewState, [key]: { ...state, scratch } } }
        }),
      markDirty: (projectId, ref) =>
        onProject(projectId, (slice) => {
          const key = M.refKey(ref)
          if (slice.dirty[key] || !openKeys(slice.history.present).has(key)) return slice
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
          frame: { ...s.frame, mobileView: s.frame.mobileView === "chat" ? "editor" : "chat" },
        })),
      showChat: () =>
        set((s) => ({ frame: { ...s.frame, mobileView: "chat", chatHidden: false } })),
      setChatHidden: (v) =>
        set((s) => (s.frame.chatHidden === v ? s : { frame: { ...s.frame, chatHidden: v } })),
      toggleChatHidden: () =>
        set((s) => ({ frame: { ...s.frame, chatHidden: !s.frame.chatHidden } })),
      showEditor,
      setSizes: (surface, layout) =>
        set((s) => ({ frame: { ...s.frame, sizes: { ...s.frame.sizes, [surface]: layout } } })),
      chatOnly: false,
      setChatOnly: (v) => set((s) => (s.chatOnly === v ? s : { chatOnly: v })),
    }
  }, persistOptions),
)

dropLegacyWorkspace()

/** The active project's slice, undefined while none is active. */
export const activeSlice = (s: Pick<LayoutStore, "projects" | "activeProjectId">) =>
  s.activeProjectId ? s.projects[s.activeProjectId] : undefined

type Roots = Pick<LayoutStore, "projects" | "activeProjectId">

/** The default target pane: the one last interacted with, else the first. Undefined without a stage. */
export function focusedPane(s: Roots): M.Pane | undefined {
  const slice = activeSlice(s)
  if (!slice) return undefined
  const layout = slice.history.present
  return (slice.lastPaneId && M.findPane(layout, slice.lastPaneId)) || M.listPanes(layout)[0]
}

/** The tab showing in the default target pane, or undefined. "Focused" means this. */
export function focusedRef(s: Roots): M.SurfaceRef | undefined {
  const pane = focusedPane(s)
  return pane?.tabs[pane.active]?.ref
}

/** Whether the active project's stage holds no tab at all. */
export function isStageEmpty(s: Roots): boolean {
  const slice = activeSlice(s)
  return !slice || M.listPanes(slice.history.present).every((p) => p.tabs.length === 0)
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
