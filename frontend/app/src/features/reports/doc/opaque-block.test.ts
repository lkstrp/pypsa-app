import { describe, expect, it } from "vitest"
import { CHART_NAME } from "./chart-node"
import { editorMarkdown, newReportEditor } from "./editor"
import { OPAQUE_NAME } from "./opaque-block"

function roundtrip(md: string): string {
  const editor = newReportEditor({ content: md, editable: true })
  const out = editorMarkdown(editor)
  editor.destroy()
  return out
}

describe("opaque block", () => {
  it.each([
    ["an unknown leaf directive", '::x{a="1"}'],
    ["an unknown container", ":::note\n\nSome nested content.\n\n:::"],
    ["a row with attrs", ':::row{cols="2"}\n\nprose\n\n:::'],
    ["a single-line comment", "<!-- refs: targets.csv abc -->"],
    ["a three-line comment", "<!-- one\ntwo\nthree -->"],
    ["a div block", "<div>\nhello\n</div>"],
    ["a script block", "<script>window.__pwned = true</script>"],
    ["a block between prose", "Before.\n\n<!-- note -->\n\nAfter."],
    ["a display math block", "$$\nx_i\n$$"],
    [
      "a multi-line aligned display math block",
      "$$\n\\begin{aligned}\na_i &= b_j \\\\\nc &= \\frac{x_1}{y_2}\n\\end{aligned}\n$$",
    ],
    ["a display math block between prose", "Before.\n\n$$\nx_i\n$$\n\nAfter."],
  ])("round trips %s byte-identical", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
  })

  it("types display math blocks as opaqueBlock", () => {
    for (const md of ["$$\nx_i\n$$", "Before.\n\n$$\nx_i\n$$\n\nAfter."]) {
      const editor = newReportEditor({ content: md, editable: true })
      const types = editor.getJSON().content?.map((n) => n.type)
      expect(types).toContain(OPAQUE_NAME)
      editor.destroy()
    }
  })

  it("lets a $$ block interrupt a paragraph", () => {
    const editor = newReportEditor({ content: "Before.\n$$\nx_i\n$$", editable: true })
    expect(editor.getJSON().content?.map((n) => n.type)).toEqual(["paragraph", OPAQUE_NAME])
    editor.destroy()
  })

  it("does not claim an unclosed $$ line", () => {
    const md = "$$\nx_i\n\nA later paragraph.\n\n- item"
    const editor = newReportEditor({ content: md, editable: true })
    const types = editor.getJSON().content?.map((n) => n.type)
    expect(types).not.toContain(OPAQUE_NAME)
    expect(types).toContain("bulletList")
    editor.destroy()
  })

  it("does not run a $$ block across a blank line to a later $$", () => {
    const md = "$$\nx_i\n\nSome text.\n\n$$\ny\n$$"
    const editor = newReportEditor({ content: md, editable: true })
    const blocks = editor.getJSON().content ?? []
    editor.destroy()
    const raws = blocks.filter((n) => n.type === OPAQUE_NAME).map((n) => n.attrs?.raw)
    expect(raws).toEqual(["$$\ny\n$$"])
    expect(
      blocks.some((n) => n.type === "paragraph" && JSON.stringify(n).includes("Some text.")),
    ).toBe(true)
  })

  it("types the blocks as opaqueBlock and renders no script element", () => {
    const md = "<script>window.__pwned = true</script>"
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0]?.type).toBe(OPAQUE_NAME)
    expect(editor.view.dom.querySelector("script")).toBeNull()
    editor.destroy()
  })

  it("leaves a ::chart line to the chart node, inside a row too", () => {
    const line = '::chart{source="statistics" form="bar"}'
    for (const md of [line, `:::row\n\n${line}\n\n:::`]) {
      const editor = newReportEditor({ content: md, editable: true })
      const top = editor.getJSON().content?.[0]
      const node = top?.type === "rowContainer" ? top.content?.[0] : top
      expect(node?.type).toBe(CHART_NAME)
      expect(editorMarkdown(editor)).toBe(md)
      editor.destroy()
    }
  })
})
