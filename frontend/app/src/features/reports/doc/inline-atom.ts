/** Keyboard behaviour shared by the inline atom nodes (`entityRef`, `opaqueInline`). */
import type { Editor } from "@tiptap/core"

/**
 * Backspace right after an inline atom named `name` deletes it as one unit. ProseMirror's
 * base keymap only does that through native contenteditable text mutation, which never
 * fires for an atom node, so without this Backspace after the chip is a no-op.
 */
export function backspaceDeletesAtom(editor: Editor, name: string): boolean {
  const { selection } = editor.state
  const { $from } = selection
  if (!selection.empty || $from.nodeBefore?.type.name !== name) return false
  return editor.commands.deleteRange({ from: $from.pos - $from.nodeBefore.nodeSize, to: $from.pos })
}
