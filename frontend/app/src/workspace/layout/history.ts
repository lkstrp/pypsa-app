import type { SectionSwitch } from "./assistant"

export const HISTORY_LIMIT = 50

/** The agent turn that produced a layout change, the chat session and the message that carried it. */
export type TurnRef = { sessionId: string; messageId: string }

/** A stored value and the section switches that crossing the step undoes or redoes. */
type Step<T> = { value: T; switches?: SectionSwitch[] }

/** A step back to a stored value, or the mark of an agent turn. */
type Entry<T> = ({ kind: "state" } & Step<T>) | { kind: "turn"; turn: TurnRef }

export interface History<T> {
  past: Entry<T>[]
  present: T
  future: Step<T>[]
}

export function createHistory<T>(present: T): History<T> {
  return { past: [], present, future: [] }
}

/** Whether there is a step or a turn mark to undo. */
export function canUndo<T>(h: History<T>): boolean {
  return h.past.length > 0
}

export function canRedo<T>(h: History<T>): boolean {
  return h.future.length > 0
}

/** Records `next` as a new undo step. Unchanged values (by identity) add nothing. */
export function commit<T>(h: History<T>, next: T): History<T> {
  if (Object.is(next, h.present)) return h
  const past = [...h.past, { kind: "state" as const, value: h.present }].slice(-HISTORY_LIMIT)
  return { past, present: next, future: [] }
}

/** Changes the present without an undo step, for example activating a tab. */
export function replace<T>(h: History<T>, next: T): History<T> {
  if (Object.is(next, h.present)) return h
  return { ...h, present: next }
}

/** Steps back to the state on top of the past. A turn on top is not a state, it is reverted, not undone. */
export function undo<T>(h: History<T>): History<T> {
  const top = h.past.at(-1)
  if (top?.kind !== "state") return h
  const { kind: _, ...step } = top
  return {
    past: h.past.slice(0, -1),
    present: top.value,
    future: [{ ...step, value: h.present }, ...h.future],
  }
}

/** The section switches the next undo restores. */
export function topSwitches<T>(h: History<T>): SectionSwitch[] {
  const top = h.past.at(-1)
  return top?.kind === "state" ? (top.switches ?? []) : []
}

/** The section switches the next redo makes again, turned around so that restoring them applies `after`. */
export function nextSwitches<T>(h: History<T>): SectionSwitch[] {
  return (h.future[0]?.switches ?? []).map((s) => ({ ...s, before: s.after, after: s.before }))
}

export function redo<T>(h: History<T>): History<T> {
  if (h.future.length === 0) return h
  const [next, ...future] = h.future
  return {
    past: [...h.past, { ...next, kind: "state", value: h.present }],
    present: next.value,
    future,
  }
}

/** Marks an agent turn on top of the past, once per message. Clears the future. */
export function markTurn<T>(h: History<T>, turn: TurnRef): History<T> {
  if (h.past.some((e) => e.kind === "turn" && e.turn.messageId === turn.messageId)) return h
  const past = [...h.past, { kind: "turn" as const, turn }].slice(-HISTORY_LIMIT)
  return { ...h, past, future: [] }
}

/** The turn on top of the past, if the next undo is a turn. */
export function topTurn<T>(h: History<T>): TurnRef | null {
  const top = h.past.at(-1)
  return top?.kind === "turn" ? top.turn : null
}

function mapSteps<T>(steps: Step<T>[], fn: (value: T) => T): Step<T>[] {
  return steps.map((s) => ({ ...s, value: fn(s.value) }))
}

/**
 * Removes a turn's mark. The future clears when the mark was on top. `strip` rewrites the
 * snapshots taken after the mark and the future, so they do not bring back what the turn undid.
 */
export function dropTurn<T>(h: History<T>, messageId: string, strip?: (value: T) => T): History<T> {
  const at = h.past.findIndex((e) => e.kind === "turn" && e.turn.messageId === messageId)
  if (at < 0) return h
  const onTop = at === h.past.length - 1
  const rewrite = (e: Entry<T>, i: number): Entry<T> =>
    strip && e.kind === "state" && i > at ? { ...e, value: strip(e.value) } : e
  const past = h.past.flatMap((e, i) => (i === at ? [] : [rewrite(e, i)]))
  const future = onTop ? [] : strip ? mapSteps(h.future, strip) : h.future
  return { ...h, past, future }
}

/** Rewrites the snapshots after a turn's mark and the future, when the mark has entries above it. */
export function mapAfterTurn<T>(h: History<T>, messageId: string, fn: (value: T) => T): History<T> {
  const at = h.past.findIndex((e) => e.kind === "turn" && e.turn.messageId === messageId)
  if (at < 0 || at === h.past.length - 1) return h
  const past = h.past.map((e, i): Entry<T> =>
    e.kind === "state" && i > at ? { ...e, value: fn(e.value) } : e,
  )
  return { ...h, past, future: mapSteps(h.future, fn) }
}

/**
 * Turns a turn's mark into a plain undo step back to `revert` of the layout right after the
 * turn, the first snapshot after the mark else the present.
 */
export function demoteTurn<T>(
  h: History<T>,
  messageId: string,
  revert: (value: T) => T,
  switches: SectionSwitch[] = [],
): History<T> {
  const at = h.past.findIndex((e) => e.kind === "turn" && e.turn.messageId === messageId)
  if (at < 0) return h
  const after = h.past.slice(at + 1).find((e) => e.kind === "state")
  const value = revert(after?.kind === "state" ? after.value : h.present)
  const past = h.past.map((e, i): Entry<T> =>
    i === at ? { kind: "state", value, ...(switches.length && { switches }) } : e,
  )
  return { ...h, past }
}
