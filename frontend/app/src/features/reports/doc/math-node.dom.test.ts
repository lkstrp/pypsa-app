import type { Editor } from "@tiptap/core"
import katex from "katex"
import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"
import { KATEX_OPTIONS } from "./math-node"

function load(md: string): Editor {
  return newReportEditor({ content: md, editable: true })
}

function roundtrip(md: string): string {
  const editor = load(md)
  const out = editorMarkdown(editor)
  editor.destroy()
  return out
}

function nodeTypes(md: string): string[] {
  const editor = load(md)
  const types = new Set<string>()
  const walk = (node: { type?: string; content?: unknown[] }) => {
    if (node.type) types.add(node.type)
    for (const child of node.content ?? []) walk(child as typeof node)
  }
  walk(editor.getJSON())
  editor.destroy()
  return [...types]
}

describe("math nodes", () => {
  it.each([
    ["inline math with a subscript", "$x_i$", "inlineMath"],
    ["math with a backslash command", "$\\frac{a}{b}$", "inlineMath"],
    ["math starting with a digit", "$2^n$", "inlineMath"],
    ["math in prose", "Let $a_b$ and $c_d$ be set.", "inlineMath"],
    ["math in a bullet", "- energy $E_i$ here", "inlineMath"],
    ["math in a table cell", "| a     | b   |\n| ----- | --- |\n| $x_i$ | y   |", "inlineMath"],
    ["math next to an entity ref", 'See :run{id="abc"} and $x_i$.', "inlineMath"],
    ["a display block", "$$\nx_i\n$$", "blockMath"],
    [
      "an aligned block",
      "$$\n\\begin{aligned}\na_i &= b_j \\\\\nc &= \\frac{x_1}{y_2}\n\\end{aligned}\n$$",
      "blockMath",
    ],
    ["a display block between prose", "Before.\n\n$$\nx_i\n$$\n\nAfter.", "blockMath"],
  ])("round trips %s as a typed node", (_label, md, type) => {
    expect(roundtrip(md)).toBe(md)
    expect(nodeTypes(md)).toContain(type)
    expect(roundtrip(roundtrip(md))).toBe(md)
  })

  it.each([
    ["prices", "$5 and $10"],
    ["an escaped dollar", "\\$x$"],
    ["a code span", "`$x_i$`"],
    ["mid-paragraph double dollars", "a $$a_i*b_j$$ b"],
    ["math in highlight", "==$x_i$=="],
    ["math in bold", "**a $x$ b**"],
  ])("round trips %s byte for byte", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
    expect(roundtrip(roundtrip(md))).toBe(md)
    expect(nodeTypes(md)).not.toContain("inlineMath")
  })

  it.each([
    ["an opening fence", "$$  \nx_i\n$$"],
    ["a closing fence", "Before.\n\n$$\nx_i\n$$ \n\nAfter."],
    ["a tab on a fence", "$$\t\nx_i\n$$"],
  ])("keeps a display block with trailing whitespace on %s verbatim", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
    expect(roundtrip(roundtrip(md))).toBe(md)
    expect(nodeTypes(md)).toContain("opaqueBlock")
    expect(nodeTypes(md)).not.toContain("blockMath")
  })

  it("keeps mid-paragraph double dollars as an opaqueInline", () => {
    expect(nodeTypes("a $$a_i*b_j$$ b")).toContain("opaqueInline")
  })

  it("saves updated inline latex unescaped", () => {
    const editor = load("a $x_i$ b")
    let pos = -1
    editor.state.doc.descendants((node, p) => {
      if (node.type.name === "inlineMath") pos = p
    })
    editor.commands.updateInlineMath({ pos, latex: "y_j \\alpha" })
    expect(editorMarkdown(editor)).toBe("a $y_j \\alpha$ b")
    editor.destroy()
  })

  it("saves updated block latex unescaped", () => {
    const editor = load("$$\nx_i\n$$")
    editor.commands.updateBlockMath({ pos: 0, latex: "y_j \\alpha" })
    expect(editorMarkdown(editor)).toBe("$$\ny_j \\alpha\n$$")
    editor.destroy()
  })

  it("escapes a typed dollar before a formula", () => {
    const editor = load("a $x_i$ b")
    editor.commands.insertContentAt(3, "$a")
    expect(editorMarkdown(editor)).toBe("a \\$a$x_i$ b")
    editor.destroy()
  })

  it("caps the size a formula can ask for", () => {
    const html = katex.renderToString(String.raw`x\rule{100000em}{100000em}`, KATEX_OPTIONS)
    expect(html).not.toMatch(/width:\s*100000em/)
    expect(html).toMatch(/width:\s*20em/)
  })

  it.each([
    ["inline math", "Let $x_i$ be."],
    ["a display block", "Before.\n\n$$\nx_i\n$$\n\nAfter."],
  ])("copies the source of %s as plain text", (_label, md) => {
    const editor = load(md)
    expect(editor.getText({ blockSeparator: "\n\n" })).toBe(md)
    editor.destroy()
  })

  it.each(["highlight", "bold", "italic", "strike"])(
    "saves %s over a formula so it reads back as the mark",
    (mark) => {
      const editor = load("a $x$ b")
      editor.commands.selectAll()
      editor.commands.setMark(mark)
      const saved = editorMarkdown(editor)
      editor.destroy()
      expect(nodeTypes(saved)).toContain("inlineMath")
      expect(roundtrip(saved)).toBe(saved)
    },
  )
})
