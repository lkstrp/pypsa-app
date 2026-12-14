import { describe, expect, it } from "vitest"
import { newReportEditor } from "./editor"

describe("report image serialization", () => {
  function renderedSrc(md: string): string | null {
    const editor = newReportEditor({
      content: md,
      editable: false,
      projectId: "p1",
    })
    const src =
      new DOMParser()
        .parseFromString(editor.getHTML(), "text/html")
        .querySelector("img")
        ?.getAttribute("src") ?? null
    editor.destroy()
    return src
  }

  it("draws a relative image from the project workdir", () => {
    expect(renderedSrc("![caption](figures/x.png)")).toMatch(
      /\/projects\/p1\/files\/figures\/x\.png\?as=inline$/,
    )
  })

  it("keeps an absolute image URL", () => {
    expect(renderedSrc("![caption](https://example.com/x.png)")).toBe("https://example.com/x.png")
  })
})
