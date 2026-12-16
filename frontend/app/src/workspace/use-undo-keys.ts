import { useEffect } from "react"
import { isMac } from "@/lib/keys"
import { redoLayout, undoLayout } from "./stage/close"

/** Whether a text field (input, textarea, select, contenteditable) has focus. */
function textFieldFocused(): boolean {
  const el = document.activeElement as HTMLElement | null
  return !!el && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName))
}

/**
 * Mod+Z undoes and Shift+Mod+Z redoes the stage's layout, unless a text field
 * has focus and its own undo applies. Mounted under a project's workspace, so
 * the keys do nothing elsewhere.
 */
export function useUndoKeys(): void {
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.altKey || e.key.toLowerCase() !== "z") return
      if (textFieldFocused()) return
      e.preventDefault()
      if (e.shiftKey) redoLayout()
      else undoLayout()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])
}
