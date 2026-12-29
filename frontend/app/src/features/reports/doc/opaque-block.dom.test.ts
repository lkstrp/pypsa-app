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
    ["an indented div block", "Before.\n\n <div>\n   hello\n </div>"],
    ["an indented comment", "Before.\n\n   <!-- note -->\n\nAfter."],
    ["an indented line break in a list item", "- a\n\n   <br>"],
    ["a script block", "<script>window.__pwned = true</script>"],
    ["a block between prose", "Before.\n\n<!-- note -->\n\nAfter."],
    ["a footnote definition", "[^1]: The source."],
    ["a footnote definition with a lazy continuation", "[^1]: The source\ncontinues here."],
    ["a footnote definition with an indented paragraph", "[^1]: The source.\n\n    More detail."],
    ["a footnote definition between prose", "Before.\n\n[^1]: The source.\n\nAfter."],
    ["two definitions back to back", "[^1]: First.\n[^2]: Second."],
  ])("round trips %s byte-identical", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
  })

  it("types display math blocks as blockMath", () => {
    for (const md of ["$$\nx_i\n$$", "Before.\n\n$$\nx_i\n$$\n\nAfter."]) {
      const editor = newReportEditor({ content: md, editable: true })
      const types = editor.getJSON().content?.map((n) => n.type)
      expect(types).toContain("blockMath")
      expect(types).not.toContain(OPAQUE_NAME)
      editor.destroy()
    }
  })

  it("lets a $$ block interrupt a paragraph", () => {
    const editor = newReportEditor({ content: "Before.\n$$\nx_i\n$$", editable: true })
    expect(editor.getJSON().content?.map((n) => n.type)).toEqual(["paragraph", "blockMath"])
    editor.destroy()
  })

  it.each(["a\n  <br>\nb **c**", "a\n   <span>b</span>\nc", "a\n  </b>\nb *c*"])(
    "keeps %j one paragraph",
    (md) => {
      const editor = newReportEditor({ content: md, editable: true })
      expect(editor.getJSON().content?.map((n) => n.type)).toEqual(["paragraph"])
      expect(editorMarkdown(editor)).toBe(md)
      editor.destroy()
    },
  )

  it("does not claim an unclosed $$ line", () => {
    const md = "$$\nx_i\n\nA later paragraph.\n\n- item"
    const editor = newReportEditor({ content: md, editable: true })
    const types = editor.getJSON().content?.map((n) => n.type)
    expect(types).not.toContain("blockMath")
    expect(types).toContain("bulletList")
    editor.destroy()
  })

  it("does not claim a $$ block whose body opens with a blank line", () => {
    const md = "$$\n\n# Heading\n$$"
    const editor = newReportEditor({ content: md, editable: true })
    const types = editor.getJSON().content?.map((n) => n.type)
    editor.destroy()
    expect(types).not.toContain("blockMath")
    expect(types).toContain("heading")
  })

  it("does not run a $$ block across a blank line to a later $$", () => {
    const md = "$$\nx_i\n\nSome text.\n\n$$\ny\n$$"
    const editor = newReportEditor({ content: md, editable: true })
    const blocks = editor.getJSON().content ?? []
    editor.destroy()
    const latex = blocks.filter((n) => n.type === "blockMath").map((n) => n.attrs?.latex)
    expect(latex).toEqual(["y"])
    expect(
      blocks.some((n) => n.type === "paragraph" && JSON.stringify(n).includes("Some text.")),
    ).toBe(true)
  })

  // The serializer joins top-level nodes with a blank line, so this case cannot round trip byte-identical.
  it("settles a definition under a paragraph line on a blank line, then holds", () => {
    const out = roundtrip("Some text.\n[^1]: The source.")
    expect(out).toBe("Some text.\n\n[^1]: The source.")
    expect(roundtrip(out)).toBe(out)
  })

  it.each([
    ["a heading", "# Next", "heading"],
    ["a task item", "- [ ] todo", "taskList"],
    ["a bullet item", "- item", "bulletList"],
    ["a blockquote", "> quoted", "blockquote"],
    ["a fence", "```\ncode\n```", "codeBlock"],
  ])("ends a footnote definition at %s on the next line", (_label, next, type) => {
    const editor = newReportEditor({ content: `[^1]: Note\n${next}`, editable: true })
    const content = editor.getJSON().content ?? []
    expect(content.map((node) => node.type)).toEqual([OPAQUE_NAME, type])
    expect(content[0]?.attrs?.raw).toBe("[^1]: Note")
    editor.destroy()
  })

  it.each([
    ["a heading", "# Next", "heading"],
    ["a task item", "- [ ] todo", "taskList"],
    ["a fence", "```\ncode\n```", "codeBlock"],
  ])("ends a footnote's indented paragraph at %s on the next line", (_label, next, type) => {
    const def = "[^1]: Note\n\n    More."
    const editor = newReportEditor({ content: `${def}\n${next}`, editable: true })
    const content = editor.getJSON().content ?? []
    expect(content.map((node) => node.type)).toEqual([OPAQUE_NAME, type])
    expect(content[0]?.attrs?.raw).toBe(def)
    editor.destroy()
  })

  it("types the blocks as opaqueBlock and renders no script element", () => {
    const md = "<script>window.__pwned = true</script>"
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0]?.type).toBe(OPAQUE_NAME)
    expect(editor.view.dom.querySelector("script")).toBeNull()
    editor.destroy()
  })

  it("types a footnote definition as opaqueBlock but not a mid-sentence reference", () => {
    const def = newReportEditor({ content: "[^1]: The source.", editable: true })
    expect(def.getJSON().content?.[0]?.type).toBe(OPAQUE_NAME)
    def.destroy()
    const ref = newReportEditor({ content: "A claim[^1] here.", editable: true })
    expect(ref.getJSON().content?.[0]?.type).toBe("paragraph")
    ref.destroy()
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

  it.each([
    "::table",
    '::table{caption="no address"}',
    '::table{address="chart:c1"}',
    '::table{address="table:t1@0"}',
    '::table{address="table:t1#rows"}',
    ':::row\n\n::table{address="table:t1"}\n\n:::',
  ])("keeps a ::table line it cannot draw: %s", (md) => {
    const editor = newReportEditor({ content: md, editable: true })
    const top = editor.getJSON().content?.[0]
    const node = top?.type === "rowContainer" ? top.content?.[0] : top
    expect(node?.type).toBe(OPAQUE_NAME)
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("keeps a table out of a row", () => {
    const md = ':::row\n\nBeside\n\n:::\n\n::table{address="table:t1"}'
    const editor = newReportEditor({ content: md, editable: true })
    const table = editor.state.doc.child(1)
    // Position 1 is inside the row, before its paragraph.
    editor.commands.insertContentAt(1, table.toJSON())
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })
})
