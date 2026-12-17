/** The inline chip shows its raw source as text in monospace, and Backspace right after it deletes it as one unit. */
import { fireEvent, render, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"

describe("opaque inline chip", () => {
  it("shows the raw text with the monospace class", async () => {
    const editor = newReportEditor({ content: "Let $x_i$ be.", editable: true })
    const { container } = render(<EditorContent editor={editor} />)
    await waitFor(() =>
      expect(container.querySelector('[data-type="opaqueInline"]')).not.toBeNull(),
    )
    const chip = container.querySelector<HTMLElement>('[data-type="opaqueInline"]')!
    expect(chip.textContent).toBe("$x_i$")
    expect(chip.classList).toContain("font-mono")
    editor.destroy()
  })

  it("a real Backspace right after the chip deletes it and leaves the surrounding text", async () => {
    const editor = newReportEditor({ content: "Let $x_i$ be.", editable: true })
    const { container } = render(<EditorContent editor={editor} />)
    await waitFor(() =>
      expect(container.querySelector('[data-type="opaqueInline"]')).not.toBeNull(),
    )
    // Doc text starts at 1, "Let " is 4 chars, and the atom counts as one position.
    editor.commands.setTextSelection(1 + "Let ".length + 1)
    fireEvent.keyDown(container.querySelector(".ProseMirror")!, { key: "Backspace" })
    expect(editorMarkdown(editor)).toBe("Let  be.")
    editor.destroy()
  })
})
