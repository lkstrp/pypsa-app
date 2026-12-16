export const HISTORY_LIMIT = 50

export interface History<T> {
  past: T[]
  present: T
  future: T[]
}

export function createHistory<T>(present: T): History<T> {
  return { past: [], present, future: [] }
}

export function canUndo<T>(h: History<T>): boolean {
  return h.past.length > 0
}

export function canRedo<T>(h: History<T>): boolean {
  return h.future.length > 0
}

/** Records `next` as a new undo step. Unchanged values (by identity) add nothing. */
export function commit<T>(h: History<T>, next: T): History<T> {
  if (Object.is(next, h.present)) return h
  const past = [...h.past, h.present].slice(-HISTORY_LIMIT)
  return { past, present: next, future: [] }
}

/** Changes the present without an undo step, for example activating a tab. */
export function replace<T>(h: History<T>, next: T): History<T> {
  if (Object.is(next, h.present)) return h
  return { ...h, present: next }
}

export function undo<T>(h: History<T>): History<T> {
  if (h.past.length === 0) return h
  const past = h.past.slice(0, -1)
  return { past, present: h.past[h.past.length - 1], future: [h.present, ...h.future] }
}

export function redo<T>(h: History<T>): History<T> {
  if (h.future.length === 0) return h
  const [present, ...future] = h.future
  return { past: [...h.past, h.present], present, future }
}
