import { Redo2, Undo2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { useShortcutLabel } from "@/lib/shortcuts/store"
import { canRedo, canUndo, useLayoutStore } from "../layout/store"
import { redoLayout, undoLayout } from "./close"

/** The layout history pair, in the last group's header. */
export function UndoRedo() {
  const undoable = useLayoutStore(canUndo)
  const redoable = useLayoutStore(canRedo)
  const undoKey = useShortcutLabel("layout.undo")
  const redoKey = useShortcutLabel("layout.redo")
  // Both show once either can act, so the arrows never move.
  if (!undoable && !redoable) return null
  return (
    <>
      <IconButton
        label="Undo"
        shortcut={undoKey}
        variant="muted"
        size="icon-xs"
        disabled={!undoable}
        onClick={undoLayout}
      >
        <Undo2 className="size-3.5" />
      </IconButton>
      <IconButton
        label="Redo"
        shortcut={redoKey}
        variant="muted"
        size="icon-xs"
        disabled={!redoable}
        onClick={redoLayout}
      >
        <Redo2 className="size-3.5" />
      </IconButton>
    </>
  )
}
