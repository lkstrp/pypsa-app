/** Math renders as KaTeX, with no script or link from untrusted LaTeX. */
import { render, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"

async function mount(content: string, editable = true) {
  const editor = newReportEditor({ content, editable })
  const view = render(<EditorContent editor={editor} />)
  await waitFor(() => expect(view.container.querySelector(".ProseMirror")).not.toBeNull())
  return { editor, container: view.container }
}

describe("math view", () => {
  it("renders inline and block math with KaTeX, the block in display mode", async () => {
    const { editor, container } = await mount("Inline $x_i$ here.\n\n$$\n\\frac{a}{b}\n$$\n")
    await waitFor(() => expect(container.querySelectorAll(".katex").length).toBe(2))
    expect(container.querySelectorAll(".katex-display").length).toBe(1)
    expect(container.querySelector('[data-type="block-math"] .katex-display')).not.toBeNull()
    expect(container.querySelector('[data-type="inline-math"] .katex-display')).toBeNull()
    editor.destroy()
  })

  it("shows bad LaTeX as KaTeX's error span with the source and saves it unchanged", async () => {
    const md = String.raw`$\frac{a$`
    const { editor, container } = await mount(md)
    await waitFor(() => expect(container.querySelector(".katex-error")).not.toBeNull())
    expect(container.querySelector(".katex-error")!.textContent).toBe(String.raw`\frac{a`)
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("shows a one-line $$ in mid-paragraph as its source chip", async () => {
    const { editor, container } = await mount("so $$a_i*b_j$$ end")
    await waitFor(() =>
      expect(container.querySelector('[data-type="opaqueInline"]')).not.toBeNull(),
    )
    expect(container.querySelector('[data-type="opaqueInline"]')!.textContent).toBe("$$a_i*b_j$$")
    editor.destroy()
  })

  it("renders no script or link from untrusted LaTeX when read-only", async () => {
    const { editor, container } = await mount(String.raw`$\href{javascript:x}{y}$`, false)
    await waitFor(() => expect(container.querySelector(".katex, .katex-error")).not.toBeNull())
    expect(container.querySelector("script")).toBeNull()
    expect(container.querySelector("a")).toBeNull()
    editor.destroy()
  })
})
