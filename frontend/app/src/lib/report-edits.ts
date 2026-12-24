/** The report version the agent last saved, per report, to tell its edit from the user's own save. */
const marks = new Map<string, number>()

const listeners = new Set<(reportId: string) => void>()

export function markAgentEdit(reportId: string, version: number): void {
  marks.set(reportId, version)
  for (const listener of listeners) listener(reportId)
}

/** Calls `listener` on every new mark, for a version adopted before its mark came. Returns the unsubscribe. */
export function onAgentEdit(listener: (reportId: string) => void): () => void {
  listeners.add(listener)
  return () => void listeners.delete(listener)
}

/** True when the mark equals `version`, and spends it. */
export function takeAgentEdit(reportId: string, version: number): boolean {
  if (marks.get(reportId) !== version) return false
  marks.delete(reportId)
  return true
}

export function clearAgentEdit(reportId: string): void {
  marks.delete(reportId)
}
