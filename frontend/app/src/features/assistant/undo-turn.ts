import type { QueryClient } from "@tanstack/react-query"
import { ApiError } from "@/lib/api/errors"
import { invalidateUndoneTurn, toast, undoAgentTurn } from "@/lib/api/queries"
import {
  keptTabs,
  noteKeptTabs,
  replaceLayout,
  revertTurn,
  turnLedger,
  useLayoutStore,
  type TurnRef,
} from "@/workspace"

/** Message ids of the turns whose undo is in flight, so the card and the shortcut post one. */
const undoing = new Set<string>()

/**
 * Undoes a turn: the server reverts its files, reports and runs, then this browser
 * reverts the tabs the turn opened. A dirty tab asks first, through the discard dialog.
 * A second call while one for the same turn is in flight does nothing.
 */
export async function undoTurn(qc: QueryClient, turn: TurnRef): Promise<void> {
  if (undoing.has(turn.messageId)) return
  undoing.add(turn.messageId)
  try {
    await undoOnce(qc, turn)
  } finally {
    undoing.delete(turn.messageId)
  }
}

async function undoOnce(qc: QueryClient, turn: TurnRef): Promise<void> {
  const projectId = useLayoutStore.getState().activeProjectId
  // A final refusal keeps the turn's tabs undoable as a plain layout step when a ledger exists.
  const dropMark = () => {
    const slice = projectId ? useLayoutStore.getState().projects[projectId] : undefined
    if (!projectId || !slice) return
    const ledger = turnLedger(turn.sessionId, turn.messageId)
    const store = useLayoutStore.getState()
    if (ledger)
      store.demoteAssistantTurn(
        projectId,
        turn.messageId,
        (l) => revertTurn(l, ledger),
        ledger.sections,
      )
    else store.revertAssistantTurn(projectId, turn.messageId, slice.history.present, [])
  }
  try {
    await undoAgentTurn(turn.sessionId, turn.messageId)
  } catch (error) {
    // The last snapshot is still publishing: the turn stays undoable once it lands.
    if (error instanceof ApiError && error.code === "publish_pending") {
      toast.error(
        "The project's last snapshot is still being published, so this turn can't be undone yet. Try again in a moment.",
      )
      return
    }
    // A run still holds the workdir: the turn stays undoable once it stops.
    if (error instanceof ApiError && error.code === "run_in_progress") {
      toast.error(
        "A run is still holding the project's files, so this turn can't be undone yet. Try again once it has stopped.",
      )
      return
    }
    // The turn is still streaming: it becomes undoable once it settles.
    if (error instanceof ApiError && error.code === "turn_running") {
      toast.error("This turn is still running. Undo it once it has finished.")
      return
    }
    // A file stands in the way: the turn stays undoable once the user moves or ignores it.
    if (error instanceof ApiError && error.code === "project_file_refused") {
      toast.error(error.message)
      return
    }
    // Any other refusal but a signed-out one stands, so the mark goes and the next undo steps through the layout.
    if (
      error instanceof ApiError &&
      error.status >= 400 &&
      error.status < 500 &&
      error.status !== 401
    ) {
      dropMark()
      toast.error("This turn can no longer be undone here.")
      return
    }
    toast.error(error instanceof Error ? error.message : "The turn could not be undone.")
    return
  }

  const slice = projectId ? useLayoutStore.getState().projects[projectId] : undefined
  const ledger = turnLedger(turn.sessionId, turn.messageId)
  if (projectId && slice) {
    const next = ledger ? revertTurn(slice.history.present, ledger) : slice.history.present
    const store = useLayoutStore.getState()
    const apply = () => {
      const { projects, revertAssistantTurn } = useLayoutStore.getState()
      if (ledger) noteKeptTabs(turn, keptTabs(ledger, next, projects[projectId].viewState))
      revertAssistantTurn(projectId, turn.messageId, next, ledger?.sections ?? [])
    }
    // The dirty-tab guard reads the active project, so it only applies while the turn's project is it.
    if (store.activeProjectId !== projectId) apply()
    // The server has undone the turn, so its mark goes even if the discard dialog is cancelled.
    else if (!replaceLayout(next, apply)) {
      // Until the dialog discards, nothing is closed or restored.
      if (ledger) noteKeptTabs(turn, keptTabs(ledger, slice.history.present, {}))
      store.dropAssistantTurn(projectId, turn.messageId, next)
    }
  }
  invalidateUndoneTurn(qc, { sessionId: turn.sessionId, projectId: projectId ?? undefined })
}
