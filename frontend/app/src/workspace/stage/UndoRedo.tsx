import type { ComponentProps } from "react"
import { Redo2, Undo2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { useShortcutLabel } from "@/lib/shortcuts/store"
import { canRedo, canUndo, useLayoutStore } from "../layout/store"
import { redoLayout, undoLayout } from "./close"

/** The layout history pair, in the last group's header or, below `md`, the title bar. */
export function UndoRedo({
  size,
  variant,
  side,
}: Pick<ComponentProps<typeof IconButton>, "size" | "variant" | "side">) {
  const undoable = useLayoutStore(canUndo)
  const redoable = useLayoutStore(canRedo)
  const undoKey = useShortcutLabel("layout.undo")
  const redoKey = useShortcutLabel("layout.redo")
  // Both show once either can act, so the arrows never move.
  if (!undoable && !redoable) return null
  const icon = size === "icon-xs" ? "size-3.5" : "size-4"
  return (
    <>
      <IconButton
        label="Undo"
        shortcut={undoKey}
        side={side}
        variant={variant}
        size={size}
        disabled={!undoable}
        onClick={undoLayout}
      >
        <Undo2 className={icon} />
      </IconButton>
      <IconButton
        label="Redo"
        shortcut={redoKey}
        side={side}
        variant={variant}
        size={size}
        disabled={!redoable}
        onClick={redoLayout}
      >
        <Redo2 className={icon} />
      </IconButton>
    </>
  )
}
