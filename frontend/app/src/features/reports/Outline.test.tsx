/** The outline, live across edits and absent without headings. */
import { useEffect, useState } from "react"
import { renderToString } from "react-dom/server"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { Editor } from "@tiptap/core"
import { EditorContent } from "@tiptap/react"
import { describe, expect, it, vi } from "vitest"
import { newReportEditor } from "./doc/editor"
import { Outline } from "./Outline"

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let editor: Editor

function Harness({ content }: { content: string }) {
  const [instance] = useState(() => newReportEditor({ content, editable: true }))
  useEffect(() => {
    editor = instance
    return () => instance.destroy()
  }, [instance])
  return (
    <div className="report-doc">
      <EditorContent editor={instance} />
      <Outline editor={instance} />
    </div>
  )
}

describe("Outline", () => {
  it("paints the headings on its first frame when the editor is already live", () => {
    const live = newReportEditor({ content: "## First", editable: true })
    const html = renderToString(<Outline editor={live} />)
    live.destroy()
    expect(html).toContain("First")
    expect(html).not.toContain("No headings")
  })

  it("lists the document's H2/H3 headings and jumps to one on click", async () => {
    render(<Harness content={"## Section One\n\nBody.\n\n### Sub\n\nMore."} />)

    expect(await screen.findByRole("button", { name: "Section One" })).toBeTruthy()
    const sub = screen.getByRole("button", { name: "Sub" })

    const scrollIntoView = vi.spyOn(HTMLElement.prototype, "scrollIntoView")
    await userEvent.click(sub)
    expect(scrollIntoView).toHaveBeenCalled()
  })

  it("stays in step with edits — a heading typed in adds an entry", async () => {
    render(<Harness content={"## Only"} />)
    expect(await screen.findByRole("button", { name: "Only" })).toBeTruthy()

    editor
      .chain()
      .insertContentAt(editor.state.doc.content.size, {
        type: "heading",
        attrs: { level: 2 },
        content: [{ type: "text", text: "Added" }],
      })
      .run()

    expect(await screen.findByRole("button", { name: "Added" })).toBeTruthy()
  })

  it("refreshes after a non-emitting setContent (conflict adoption), not just a normal edit", async () => {
    render(<Harness content={"## Only"} />)
    expect(await screen.findByRole("button", { name: "Only" })).toBeTruthy()

    // Conflict adoption in `use-report-doc.ts` replaces the doc without emitting `update`.
    editor.commands.setContent("## Theirs", { contentType: "markdown", emitUpdate: false })

    expect(await screen.findByRole("button", { name: "Theirs" })).toBeTruthy()
    expect(screen.queryByRole("button", { name: "Only" })).toBeNull()
  })

  it("shows a muted line when the document carries no headings", () => {
    render(<Harness content="Just a paragraph." />)

    expect(screen.getByText("No headings")).toBeTruthy()
  })

  it("ignores H1/H4+ - the page contract only ever puts H2/H3 in the body", async () => {
    render(<Harness content={"# Title\n\n#### Detail"} />)

    // Neither H1 nor H4 gets an entry, so the outline has nothing to show.
    expect(screen.getByText("No headings")).toBeTruthy()
  })
})
