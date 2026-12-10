import { describe, expect, it } from "vitest"
import { newReportEditor } from "./editor"

describe("report image rendering", () => {
  function renderedSrc(md: string): string | null {
    const editor = newReportEditor({ content: md, editable: false, projectId: "p1" })
    const src = editor.view.dom.querySelector("img")?.getAttribute("src") ?? null
    editor.destroy()
    return src
  }

  it("draws a relative image from the project workdir", () => {
    expect(renderedSrc("![caption](figures/x.png)")).toMatch(
      /\/projects\/p1\/workdir\/figures\/x\.png$/,
    )
  })

  it("keeps an absolute image URL", () => {
    expect(renderedSrc("![caption](https://example.com/x.png)")).toBe("https://example.com/x.png")
  })
})
