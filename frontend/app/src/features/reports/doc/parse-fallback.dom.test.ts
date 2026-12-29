import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { Editor } from "@tiptap/core"
import { editorMarkdown, newReportEditor, setReportMarkdown } from "./editor"
import { blockScope, MAX_BLOCK_DEPTH } from "./report-marked"
import { inRowSource } from "./row-node"

const DEEP_QUOTE = ">".repeat(2000)
const BROKEN = {
  "a deep quote": DEEP_QUOTE,
  "a deep list line": `${"- ".repeat(600)}a`,
  "a long list line": `${"- ".repeat(10_000)}x`,
  "a lazy quote line before a heading": "> a. b\nc\n# Heading",
  // Throws inside the trial lex of a table header.
  "a deep quote as a table header": `${DEEP_QUOTE} a | b\n|---|---|`,
  // Throws while a row's columns are lexed.
  "a deep quote in a row": `:::row\n${DEEP_QUOTE}\n:::`,
}

const open = (content: string) => newReportEditor({ content, editable: true })
const blocks = (editor: Editor) => editor.getJSON().content!.map((node) => node.type)

let warn: ReturnType<typeof vi.spyOn>
beforeEach(() => {
  warn = vi.spyOn(console, "warn").mockImplementation(() => {})
})
afterEach(() => warn.mockRestore())

describe.each(Object.entries(BROKEN))("%s", (_, line) => {
  const body = `\n\n${line}\n\n\n\nafter  \n`

  it("opens as source and saves back byte for byte", () => {
    const editor = open(body)
    expect(blocks(editor)).toEqual(["opaqueBlock"])
    expect(editorMarkdown(editor)).toBe(body)
    expect(warn).toHaveBeenCalled()

    // The editor appends an empty paragraph after a trailing atom block.
    editor.commands.insertContentAt(editor.state.doc.content.size, { type: "paragraph" })
    expect(blocks(editor)).toContain("paragraph")
    expect(editorMarkdown(editor)).toBe(body)
  })

  it("is set as source on an open editor, emitting an update only when asked", () => {
    const onUpdate = vi.fn()
    const editor = newReportEditor({ content: "Body.", editable: true, onUpdate })

    setReportMarkdown(editor, body, { emitUpdate: false })
    expect(editorMarkdown(editor)).toBe(body)
    expect(onUpdate).not.toHaveBeenCalled()

    setReportMarkdown(editor, "Body.", { emitUpdate: false })
    setReportMarkdown(editor, body, { emitUpdate: true })
    expect(editorMarkdown(editor)).toBe(body)
    expect(onUpdate).toHaveBeenCalled()
  })

  it("leaves the next parse intact", () => {
    const next = "| `x|y` |\n| --- |\n| b |\n\n:::row\n**c**\n\n+++\n\nd\n:::"
    const expected = open(next).getJSON()
    const editor = open("Body.")

    setReportMarkdown(editor, body, { emitUpdate: false })
    expect(blockScope()).toBeUndefined()
    expect(inRowSource()).toBe(false)
    setReportMarkdown(editor, next, { emitUpdate: false })

    expect(blocks(editor).slice(0, 2)).toEqual(["table", "rowContainer"])
    // The edit appends an empty paragraph that opening the same markdown does not have.
    expect(editor.getJSON().content!.slice(0, 2)).toEqual(expected.content)
    expect(open(next).getJSON()).toEqual(expected)
  })
})

it.each([
  ["quotes", ">"],
  ["bullets", "- "],
])("parses %s up to the depth limit and opens deeper ones as source", (_, marker) => {
  // The document itself is the first level.
  const nested = (levels: number) => `${marker.repeat(levels)} a | b\nlazy`
  expect(blocks(open(nested(MAX_BLOCK_DEPTH - 1)))).not.toContain("opaqueBlock")
  expect(warn).not.toHaveBeenCalled()

  const deeper = nested(MAX_BLOCK_DEPTH)
  const editor = open(deeper)
  expect(blocks(editor)).toEqual(["opaqueBlock"])
  expect(editorMarkdown(editor)).toBe(deeper)
})

it("sets markdown that parses as usual", () => {
  const editor = open("Body.")
  setReportMarkdown(editor, "# Title", { emitUpdate: false })
  expect(blocks(editor)[0]).toBe("heading")
  expect(warn).not.toHaveBeenCalled()
})

it("trims a document that holds more than one opaque block", () => {
  expect(editorMarkdown(open("<!-- a -->\n\n\n\ntext\n"))).toBe("<!-- a -->\n\ntext")
})
