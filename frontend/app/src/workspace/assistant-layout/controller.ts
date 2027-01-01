/**
 * Applies the assistant's layout steps to the stage as they arrive. A turn's layout part is
 * cumulative, so each step is applied once, from the ledger of what this browser has applied
 * for that message. Steps queue per project behind view transitions and, for a project that is
 * not on screen, until it opens. The ledger also lets the turn be undone.
 */
import { useShallow } from "zustand/react/shallow"
import type { AgentSessionView, LayoutPart, StageSurface } from "@/lib/api/types"
import { isRecord } from "@/lib/persisted"
import { readUserJson, writeUserJson } from "@/lib/user-storage"
import {
  applyAdds,
  mergeSwitch,
  slotOf,
  type Adds,
  type SectionFields,
  type SectionSwitch,
  type TurnLedger,
} from "../layout/assistant"
import type { TurnRef } from "../layout/history"
import { listTabs, refKey, type Layout, type SurfaceRef } from "../layout/model"
import { focusedGroup, refOf, shownRefs, useLayoutStore } from "../layout/store"
import { addressTab, reveal } from "../reveal"
import { hasRoomBeside } from "../window-fit"
import { fromWireSurface } from "./wire"

/** Kept per user. Session id to message id to the turn's ledger, and a session missing here was never watched. */
export const TURNS_KEY = "pypsa-assistant-turns"
/** Ledgers kept per session, newest last. */
const MESSAGES_PER_SESSION = 50

type Turns = Record<string, Record<string, TurnLedger>>

const isRef = (v: unknown): v is SurfaceRef =>
  isRecord(v) && typeof v.kind === "string" && typeof v.id === "string"
const isRefs = (v: unknown): boolean => Array.isArray(v) && v.every(isRef)
const isSlots = (v: unknown): boolean =>
  Array.isArray(v) &&
  v.every(
    (e) =>
      isRecord(e) &&
      isRef(e.ref) &&
      typeof e.group === "number" &&
      isRefs(e.mates) &&
      isRefs(e.others),
  )
const isFields = (v: unknown): boolean =>
  isRecord(v) &&
  (v.section === undefined || typeof v.section === "string") &&
  (v.item === undefined || typeof v.item === "string")
const isSwitches = (v: unknown): boolean =>
  Array.isArray(v) &&
  v.every((e) => isRecord(e) && isRef(e.ref) && isFields(e.before) && isFields(e.after))
const isLedger = (v: unknown): v is TurnLedger =>
  isRecord(v) &&
  typeof v.applied === "number" &&
  isSlots(v.opened) &&
  isSlots(v.closed) &&
  isRefs(v.activeBefore) &&
  isRefs(v.shownAfter) &&
  isSwitches(v.sections) &&
  (v.kept === undefined || isRefs(v.kept))
const isTurns = (v: unknown): v is Turns =>
  isRecord(v) && Object.values(v).every((s) => isRecord(s) && Object.values(s).every(isLedger))

const readTurns = (): Turns => readUserJson(TURNS_KEY, isTurns) ?? {}

function writeLedger(sessionId: string, messageId: string, ledger: TurnLedger) {
  const all = readTurns()
  const { [messageId]: _old, ...rest } = all[sessionId] ?? {}
  const kept = Object.entries({ ...rest, [messageId]: ledger }).slice(-MESSAGES_PER_SESSION)
  writeUserJson(TURNS_KEY, { ...all, [sessionId]: Object.fromEntries(kept) })
}

const emptyLedger = (): TurnLedger => ({
  applied: 0,
  opened: [],
  closed: [],
  activeBefore: [],
  shownAfter: [],
  sections: [],
})

/** What this browser applied of a turn, for its undo, or null when it applied nothing. */
export function turnLedger(sessionId: string, messageId: string): TurnLedger | null {
  return readTurns()[sessionId]?.[messageId] ?? null
}

/** Records the tabs a turn's undo left alone. The layout write that follows shows it. */
export function noteKeptTabs({ sessionId, messageId }: TurnRef, kept: SurfaceRef[]) {
  const ledger = turnLedger(sessionId, messageId)
  if (ledger) writeLedger(sessionId, messageId, { ...ledger, kept })
}

/** Which of `tabs` the turn's undo left alone in this browser, as `kind:id`. */
export function useKeptTabs(
  turn: TurnRef | undefined,
  tabs: StageSurface[],
  projectId: string | null,
): string[] {
  // Read in the store's selector, since an undo writes the ledger and then the store.
  return useLayoutStore(
    useShallow((state) => {
      const ledger = turn && turnLedger(turn.sessionId, turn.messageId)
      const present = projectId && state.projects[projectId]?.history.present
      if (!ledger || !present) return []
      // An undo in another browser recorded nothing here and left this stage alone.
      const kept = ledger.kept ?? listTabs(present).map((t) => t.ref)
      const keys = new Set(kept.map(refKey))
      return tabs.flatMap(({ kind, id }) => {
        const ref = fromWireSurface({ kind, id }, projectId)
        return ref && keys.has(refKey(ref)) ? [`${kind}:${id}`] : []
      })
    }),
  )
}

/** Reports a layout that was not applied, for the feedback evidence. */
function warnDropped(messageId: string, reason: string) {
  console.warn(`Assistant layout ${messageId} was not applied: ${reason}`)
}

/** Marks a session as watched by this browser, so its snapshots deliver layouts. */
export function watchSession(sessionId: string) {
  const all = readTurns()
  if (all[sessionId] === undefined) writeUserJson(TURNS_KEY, { ...all, [sessionId]: {} })
}

/** A view transition for the change, unless the browser has none or the user wants less motion. */
function animated(change: () => void) {
  const doc = document as Document & {
    startViewTransition?: (cb: () => void) => unknown
  }
  const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches
  if (doc.startViewTransition && !reduce) doc.startViewTransition(change)
  else change()
}

function addsOf(
  adds: LayoutPart["adds"],
  projectId: string,
  onUnmappable?: (kind: string) => void,
): Adds {
  return adds.flatMap((a) => {
    const surface = fromWireSurface(a.surface, projectId)
    if (!surface) {
      onUnmappable?.(a.surface.kind)
      return []
    }
    const anchor = a.anchor ? fromWireSurface(a.anchor, projectId) : null
    return [{ surface, slot: a.slot, anchor }]
  })
}

/** Steps of one turn that wait to be written. */
type Delta = {
  sessionId: string
  messageId: string
  adds: LayoutPart["adds"]
}

/** Per project, the steps waiting to be written, oldest first. */
const pending = new Map<string, Delta[]>()
/** Steps of a message handed to the queue so far, so a repeated part queues nothing twice. */
const queued = new Map<string, number>()
/** Projects with a write waiting on its view transition. */
const writing = new Set<string>()

/**
 * The shown tab of each group this step changed that the turn had not touched before.
 * A group counts as touched once it holds a tab the turn opened or recorded as shown.
 */
function newlyTouchedActive(present: Layout, after: Layout, ledger: TurnLedger): SurfaceRef[] {
  const known = new Set([...ledger.opened.map((o) => o.ref), ...ledger.activeBefore].map(refKey))
  const keysOf = (g: Layout["groups"][number]) => g.tabs.map((t) => refKey(t.ref))
  return present.groups.flatMap((g) => {
    const shown = g.tabs[g.active]?.ref
    if (!shown || keysOf(g).some((k) => known.has(k))) return []
    const now = after.groups.find((a) => a.id === g.id)
    const unchanged =
      now &&
      keysOf(now).join() === keysOf(g).join() &&
      now.tabs[now.active]?.ref &&
      refKey(now.tabs[now.active].ref) === refKey(shown)
    return unchanged ? [] : [shown]
  })
}

/** The tabs the turn left shown, with this step's shown tab replacing the turn's earlier one in each group it changed. */
function shownAfter(present: Layout, after: Layout, ledger: TurnLedger): SurfaceRef[] {
  const changed = after.groups.flatMap((g) => {
    const now = g.tabs[g.active]?.ref
    const was = present.groups.find((p) => p.id === g.id)
    const prev = was?.tabs[was.active]?.ref
    return now && !(prev && refKey(prev) === refKey(now)) ? [{ group: g, ref: now }] : []
  })
  const replaced = (ref: SurfaceRef) =>
    changed.some(({ group }) => group.tabs.some((t) => refKey(t.ref) === refKey(ref)))
  return [...ledger.shownAfter.filter((r) => !replaced(r)), ...changed.map((c) => c.ref)]
}

const storedFields = (projectId: string, ref: SurfaceRef): SectionFields => {
  const fields = useLayoutStore.getState().projects[projectId]?.viewState[refKey(ref)]?.fields
  return { section: fields?.section, item: fields?.item }
}

/**
 * Takes each add's section and item to its tab, in order, for the tabs on the stage. Returns the
 * ledger's switches with the ones this step made, recorded only where the section changed.
 */
function revealAdds(
  projectId: string,
  adds: LayoutPart["adds"],
  layout: Layout,
  switches: SectionSwitch[],
): SectionSwitch[] {
  const onStage = new Set(listTabs(layout).map((t) => refKey(t.ref)))
  let out = switches
  for (const add of adds) {
    if (!add.section && !add.item) continue
    const address = {
      surface: `${add.surface.kind}:${add.surface.id}`,
      section: add.section,
      item: add.item,
    }
    const tab = addressTab(address, projectId)
    if (!tab) continue
    const ref = refOf(tab.desc)
    if (!onStage.has(refKey(ref))) continue
    const before = storedFields(projectId, ref)
    if (!reveal(address, projectId, { placed: true })) continue
    const after = storedFields(projectId, ref)
    if (before.section !== after.section) out = mergeSwitch(out, { ref, before, after })
  }
  return out
}

/** Writes the project's waiting steps in order, each on the stage as it is by then. */
function commit(projectId: string) {
  const state = useLayoutStore.getState()
  if (state.activeProjectId !== projectId || !state.projects[projectId]) return
  const deltas = pending.get(projectId) ?? []
  pending.delete(projectId)
  for (const delta of deltas) {
    const slice = useLayoutStore.getState().projects[projectId]
    const present = slice.history.present
    // A compare is dirty when either half is.
    const guard = {
      isDirty: (ref: SurfaceRef) => shownRefs(ref, projectId).some((r) => !!slice.dirty[refKey(r)]),
    }
    const unmappable = new Set<string>()
    const { layout } = applyAdds(
      present,
      addsOf(delta.adds, projectId, (k) => unmappable.add(k)),
      guard,
      {
        focused: focusedGroup(useLayoutStore.getState())?.id ?? null,
        room: hasRoomBeside(),
        max: useLayoutStore.getState().frame.maxGroups,
      },
    )
    // A step that changes no tab or group leaves no undo mark.
    if (JSON.stringify(layout) !== JSON.stringify(present))
      useLayoutStore.getState().applyAssistant(projectId, layout, {
        sessionId: delta.sessionId,
        messageId: delta.messageId,
      })
    const after = useLayoutStore.getState().projects[projectId].history.present
    const ledger = turnLedger(delta.sessionId, delta.messageId) ?? emptyLedger()
    const next = { ...ledger, applied: ledger.applied + delta.adds.length }
    next.activeBefore = [...ledger.activeBefore, ...newlyTouchedActive(present, after, ledger)]
    next.shownAfter = shownAfter(present, after, ledger)
    const onStageBefore = new Set(listTabs(present).map((t) => refKey(t.ref)))
    const onStageAfter = new Set(listTabs(after).map((t) => refKey(t.ref)))
    for (const { ref } of listTabs(after)) {
      if (onStageBefore.has(refKey(ref))) continue
      next.opened = [...next.opened, slotOf(after, ref)]
    }
    for (const { ref } of listTabs(present)) {
      if (onStageAfter.has(refKey(ref))) continue
      const key = refKey(ref)
      // A tab the turn opened itself and then cut was never the user's to get back.
      if (next.opened.some((o) => refKey(o.ref) === key))
        next.opened = next.opened.filter((o) => refKey(o.ref) !== key)
      else next.closed = [...next.closed, slotOf(present, ref)]
    }
    if (unmappable.size)
      warnDropped(delta.messageId, `unmappable-surface:${[...unmappable].join(",")}`)
    next.sections = revealAdds(projectId, delta.adds, after, next.sections)
    writeLedger(delta.sessionId, delta.messageId, next)
    if (next.sections.length)
      useLayoutStore.getState().markTurn(projectId, {
        sessionId: delta.sessionId,
        messageId: delta.messageId,
      })
    const named = addsOf(delta.adds, projectId).map((a) => a.surface)
    if (named.some((r) => !onStageAfter.has(refKey(r)))) warnDropped(delta.messageId, "not-placed")
  }
  drain(projectId)
}

/** Schedules a write of everything waiting, unless one is already scheduled or the project is off screen. */
function drain(projectId: string) {
  if (writing.has(projectId) || !pending.get(projectId)?.length) return
  const state = useLayoutStore.getState()
  if (state.activeProjectId !== projectId || !state.projects[projectId]) return
  writing.add(projectId)
  animated(() => {
    writing.delete(projectId)
    commit(projectId)
  })
}

// Steps for a project wait until it becomes active.
useLayoutStore.subscribe((state, prev) => {
  const id = state.activeProjectId
  if (id !== prev.activeProjectId && id) drain(id)
})

const queueKey = (sessionId: string, messageId: string) => `${sessionId}\n${messageId}`

/** Queues the steps of a message's cumulative part that were neither applied nor queued yet. */
function receiveLayoutPart(
  projectId: string,
  sessionId: string,
  messageId: string,
  part: LayoutPart,
) {
  const ledger = turnLedger(sessionId, messageId)
  const key = queueKey(sessionId, messageId)
  const from = Math.max(ledger?.applied ?? 0, queued.get(key) ?? 0)
  if (part.adds.length <= from) return
  queued.set(key, part.adds.length)
  const delta: Delta = { sessionId, messageId, adds: part.adds.slice(from) }
  pending.set(projectId, [...(pending.get(projectId) ?? []), delta])
  drain(projectId)
}

/** The newest layout of an active assistant message, open or settled. */
function newestLayout(
  view: AgentSessionView | undefined,
): { messageId: string; part: LayoutPart } | null {
  const messages = view?.messages ?? []
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i]
    if (m.role !== "assistant" || !m.active) continue
    const parts = m.parts.parts ?? []
    for (let p = parts.length - 1; p >= 0; p--) {
      const part = parts[p]
      if (part.type === "layout") return { messageId: m.id, part }
    }
  }
  return null
}

/** The first snapshot of a session marks its layouts as applied, and later ones deliver the newest one's steps. */
function receiveSnapshot(projectId: string, sessionId: string, view: AgentSessionView | undefined) {
  if (readTurns()[sessionId] === undefined) {
    watchSession(sessionId)
    for (const m of view?.messages ?? []) {
      const parts = m.parts.parts ?? []
      const layout = parts.findLast((p) => p.type === "layout")
      if (m.role === "assistant" && layout?.type === "layout")
        writeLedger(sessionId, m.id, {
          ...emptyLedger(),
          applied: layout.adds.length,
        })
    }
    const newest = newestLayout(view)
    const settled = view?.messages?.find((m) => m.id === newest?.messageId)?.status === "complete"
    if (newest && settled) warnDropped(newest.messageId, "unwatched-session")
    return
  }
  const newest = newestLayout(view)
  if (!newest) return
  const message = view?.messages?.find((m) => m.id === newest.messageId)
  // An older attempt this browser never ledgered is seeded as applied, never replayed.
  const older =
    message?.version_count != null &&
    message.version_index != null &&
    message.version_index < message.version_count
  if (older && !turnLedger(sessionId, newest.messageId))
    writeLedger(sessionId, newest.messageId, {
      ...emptyLedger(),
      applied: newest.part.adds.length,
    })
  else receiveLayoutPart(projectId, sessionId, newest.messageId, newest.part)
}

/** The `useSessionView` options that feed one session's stream into the controller. */
export function layoutCallbacks(projectId: string, sessionId: string) {
  return {
    onLayoutPart: (messageId: string, part: LayoutPart) =>
      readTurns()[sessionId] !== undefined &&
      receiveLayoutPart(projectId, sessionId, messageId, part),
    onTurnChanged: (messageId: string) =>
      useLayoutStore.getState().markTurn(projectId, { sessionId, messageId }),
    onLayoutSnapshot: (view: AgentSessionView | undefined) =>
      receiveSnapshot(projectId, sessionId, view),
  }
}

/** Drops all queued steps and write state, for tests. */
export function resetController() {
  pending.clear()
  queued.clear()
  writing.clear()
}
