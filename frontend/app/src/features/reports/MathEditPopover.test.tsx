/** Opening, saving, undo and refusals of the formula popover. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { EditorContent } from "@tiptap/react"
import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { MathEditPopover } from "./MathEditPopover"

async function mount(content: string, editable = true) {
  const editor = newReportEditor({ content, editable })
  const view = render(
    <>
      <EditorContent editor={editor} />
      <button type="button">outside</button>
      <MathEditPopover editor={editor} />
    </>,
  )
  await waitFor(() => expect(view.container.querySelector(".katex")).not.toBeNull())
  const user = userEvent.setup()
  return { editor, container: view.container, user }
}

const INLINE = "Say $x_i$ now."
const BLOCK = "Before\n\n$$\na+b\n$$\n\nAfter"

async function openFormula(container: HTMLElement, sel: string) {
  // jsdom has no `elementFromPoint`, which ProseMirror's mousedown needs, so click without a pointer.
  fireEvent.click(container.querySelector(sel)!)
  return screen.findByRole("textbox", {
    name: /latex/i,
  }) as Promise<HTMLInputElement>
}

describe("MathEditPopover", () => {
  it("opens with the source of the clicked formula", async () => {
    const { editor, container } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    expect(field.value).toBe("x_i")
    editor.destroy()
  })

  it("Enter saves an inline formula", async () => {
    const { editor, container, user } = await mount(INLINE)
    await openFormula(container, '[data-type="inline-math"]')
    await user.type(screen.getByRole("textbox", { name: /latex/i }), "^2{Enter}")
    expect(editorMarkdown(editor)).toBe("Say $x_i^2$ now.")
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    editor.destroy()
  })

  it("Enter adds a line in a display formula and Cmd+Enter saves it", async () => {
    const { editor, container, user } = await mount(BLOCK)
    const field = await openFormula(container, '[data-type="block-math"]')
    await user.type(field, "{Enter}c")
    expect(field.value).toBe("a+b\nc")
    expect(editorMarkdown(editor)).toBe(BLOCK)
    await user.keyboard("{Meta>}{Enter}{/Meta}")
    expect(editorMarkdown(editor)).toBe("Before\n\n$$\na+b\nc\n$$\n\nAfter")
    editor.destroy()
  })

  it("Escape discards", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "zz{Escape}")
    expect(editorMarkdown(editor)).toBe(INLINE)
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    editor.destroy()
  })

  it("Done saves", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "k")
    await user.click(screen.getByRole("button", { name: "Done" }))
    expect(editorMarkdown(editor)).toBe("Say $x_ik$ now.")
    editor.destroy()
  })

  it("an outside click saves", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "k")
    await user.click(screen.getByRole("button", { name: "outside" }))
    await waitFor(() => expect(editorMarkdown(editor)).toBe("Say $x_ik$ now."))
    editor.destroy()
  })

  it("clearing the field and saving removes the formula", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.clear(field)
    await user.keyboard("{Enter}")
    expect(editorMarkdown(editor)).toBe("Say  now.")
    editor.destroy()
  })

  it("one undo restores the original markdown after a saved edit", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "abc{Enter}")
    expect(editorMarkdown(editor)).not.toBe(INLINE)
    editor.commands.undo()
    expect(editorMarkdown(editor)).toBe(INLINE)
    editor.destroy()
  })

  it("previews the draft while typing and leaves the markdown until save", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "yz")
    const preview = screen.getByTestId("math-preview")
    await waitFor(() => expect(preview.textContent).toContain("yz"))
    expect(preview.querySelector(".katex")).not.toBeNull()
    expect(editorMarkdown(editor)).toBe(INLINE)
    editor.destroy()
  })

  it("shows the parse error of invalid LaTeX and saves it as written", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.clear(field)
    await user.type(field, "\\frac{{a")
    expect((await screen.findByRole("alert")).textContent).toMatch(/\S/)
    await user.keyboard("{Enter}")
    expect(editorMarkdown(editor)).toBe(String.raw`Say $\frac{a$ now.`)
    editor.destroy()
  })

  it("refuses a draft with a bare dollar and keeps the node", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "$q{Enter}")
    expect((await screen.findByRole("alert")).textContent).toContain("Escape `$` as `\\$`")
    expect(editorMarkdown(editor)).toBe(INLINE)
    editor.destroy()
  })

  it("refuses an escaped pipe in a table cell formula", async () => {
    const table = "| a     | b   |\n| ----- | --- |\n| $x_i$ | y   |"
    const { editor, container, user } = await mount(table)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "\\|{Enter}")
    expect((await screen.findByRole("alert")).textContent).toContain("table cell")
    expect(editorMarkdown(editor)).toBe(table)
    editor.destroy()
  })

  it("saves a line break before a pipe in a table cell formula", async () => {
    const table = "| a     | b   |\n| ----- | --- |\n| $x_i$ | y   |"
    const { editor, container, user } = await mount(table)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "\\\\|{Enter}")
    const saved = editorMarkdown(editor)
    expect(saved).toContain("$x_i\\\\\\|$")
    const reloaded = newReportEditor({ content: saved, editable: false })
    expect(editorMarkdown(reloaded)).toBe(saved)
    let latex = ""
    reloaded.state.doc.descendants((node) => {
      if (node.type.name === "inlineMath") latex = node.attrs.latex as string
    })
    expect(latex).toBe("x_i\\\\|")
    reloaded.destroy()
    editor.destroy()
  })

  it("saves an escaped pipe outside a table", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "\\|{Enter}")
    expect(editorMarkdown(editor)).toBe("Say $x_i\\|$ now.")
    editor.destroy()
  })

  it("refuses a display draft with a blank line", async () => {
    const { editor, container, user } = await mount(BLOCK)
    const field = await openFormula(container, '[data-type="block-math"]')
    await user.type(field, "{Enter}{Enter}c")
    await user.keyboard("{Meta>}{Enter}{/Meta}")
    expect((await screen.findByRole("alert")).textContent).toContain("blank line")
    expect(editorMarkdown(editor)).toBe(BLOCK)
    editor.destroy()
  })

  it("closes when the server copy replaces the document without an update event", async () => {
    const { editor, container, user } = await mount(INLINE)
    const field = await openFormula(container, '[data-type="inline-math"]')
    await user.type(field, "k")
    editor.commands.setContent("Theirs $y$ and $x_i$.", {
      contentType: "markdown",
      emitUpdate: false,
    })
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
    expect(editorMarkdown(editor)).toBe("Theirs $y$ and $x_i$.")
    editor.destroy()
  })

  it("opens nothing in a read-only editor", async () => {
    const { editor, container, user } = await mount(INLINE, false)
    fireEvent.click(container.querySelector('[data-type="inline-math"]')!)
    await user.tab()
    expect(screen.queryByRole("dialog")).toBeNull()
    editor.destroy()
  })
})
