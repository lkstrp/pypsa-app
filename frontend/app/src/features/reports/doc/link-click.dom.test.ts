import { afterEach, describe, expect, it, vi } from "vitest"
import { newReportEditor } from "./editor"

afterEach(() => vi.restoreAllMocks())

/** Clicks the link's text the way ProseMirror does, through every plugin's `handleClick`. */
function clickLink({ editable, button = 0 }: { editable: boolean; button?: number }) {
  const open = vi.spyOn(window, "open").mockReturnValue(null)
  const editor = newReportEditor({ content: "see [**docs**](https://example.org/a)", editable })
  const inner = editor.view.dom.querySelector("a strong, strong a")!
  const event = new MouseEvent("mouseup", { button, bubbles: true })
  inner.dispatchEvent(event)
  const pos = editor.view.posAtDOM(inner, 0)
  editor.view.someProp("handleClick", (handle) => handle(editor.view, pos, event))
  editor.destroy()
  return open
}

describe("a click on a report link", () => {
  it("opens an editable report's link once, without access to this tab", () => {
    const open = clickLink({ editable: true })
    expect(open.mock.calls).toEqual([["https://example.org/a", "_blank", "noopener,noreferrer"]])
  })

  it("leaves a read-only report's link to the browser", () => {
    expect(clickLink({ editable: false })).not.toHaveBeenCalled()
  })

  it("ignores a middle click", () => {
    expect(clickLink({ editable: true, button: 1 })).not.toHaveBeenCalled()
  })
})
