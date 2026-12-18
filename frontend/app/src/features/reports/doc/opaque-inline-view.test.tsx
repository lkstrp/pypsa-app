/** The inline chip shows its source in monospace, or a footnote label as a superscript, and Backspace right after it deletes it as one unit. */
import { fireEvent, render, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"

describe("opaque inline chip", () => {
  it("shows the raw text with the monospace class", async () => {
    const editor = newReportEditor({ content: "Press <kbd>Ctrl</kbd> now.", editable: true })
    const { container } = render(<EditorContent editor={editor} />)
    await waitFor(() =>
      expect(container.querySelector('[data-type="opaqueInline"]')).not.toBeNull(),
    )
    const chip = container.querySelector<HTMLElement>('[data-type="opaqueInline"]')!
    expect(chip.textContent).toBe("<kbd>Ctrl</kbd>")
    expect(chip.classList).toContain("font-mono")
    editor.destroy()
  })

  it("a real Backspace right after the chip deletes it and leaves the surrounding text", async () => {
    const editor = newReportEditor({ content: "Press <kbd>Ctrl</kbd> now.", editable: true })
    const { container } = render(<EditorContent editor={editor} />)
    await waitFor(() =>
      expect(container.querySelector('[data-type="opaqueInline"]')).not.toBeNull(),
    )
    // Doc text starts at 1, "Press " is 6 chars, and the atom counts as one position.
    editor.commands.setTextSelection(1 + "Press ".length + 1)
    fireEvent.keyDown(container.querySelector(".ProseMirror")!, { key: "Backspace" })
    expect(editorMarkdown(editor)).toBe("Press  now.")
    editor.destroy()
  })

  it.each([true, false])(
    "shows a footnote reference as a superscript of its label (editable: %s)",
    async (editable) => {
      const editor = newReportEditor({ content: "Term[^1] here.", editable })
      const { container } = render(<EditorContent editor={editor} />)
      await waitFor(() =>
        expect(container.querySelector('sup[data-type="opaqueInline"]')).not.toBeNull(),
      )
      const sup = container.querySelector<HTMLElement>('sup[data-type="opaqueInline"]')!
      expect(sup.textContent).toBe("1")
      expect(container.textContent).not.toContain("[^")
      editor.destroy()
    },
  )

  it("shows inline HTML as its source and renders none of it", async () => {
    const editor = newReportEditor({ content: "Press <kbd>Ctrl</kbd>", editable: true })
    const { container } = render(<EditorContent editor={editor} />)
    await waitFor(() =>
      expect(container.querySelector('[data-type="opaqueInline"]')).not.toBeNull(),
    )
    const chip = container.querySelector<HTMLElement>('[data-type="opaqueInline"]')!
    expect(chip.textContent).toBe("<kbd>Ctrl</kbd>")
    expect(container.querySelector("kbd")).toBeNull()
    editor.destroy()
  })

  it("a real Backspace right after a footnote reference deletes it", async () => {
    const editor = newReportEditor({ content: "Term[^1]", editable: true })
    const { container } = render(<EditorContent editor={editor} />)
    await waitFor(() =>
      expect(container.querySelector('sup[data-type="opaqueInline"]')).not.toBeNull(),
    )
    editor.commands.setTextSelection(1 + "Term".length + 1)
    fireEvent.keyDown(container.querySelector(".ProseMirror")!, { key: "Backspace" })
    expect(editorMarkdown(editor)).toBe("Term")
    editor.destroy()
  })
})
