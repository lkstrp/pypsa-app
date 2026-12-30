import type { Editor, JSONContent } from "@tiptap/core"
import { afterEach, describe, expect, it } from "vitest"
import { fastestMs } from "@/test/fastest-ms"
import { editorMarkdown, newReportEditor } from "./editor"

const BOUND_MS = 1000
const editors: Editor[] = []

function open(content: string | JSONContent): Editor {
  const editor = newReportEditor({ content: "", editable: true })
  editors.push(editor)
  if (typeof content === "string") {
    editor.commands.setContent(editor.markdown!.parse(content))
  } else editor.commands.setContent(content)
  return editor
}

afterEach(() => {
  for (const editor of editors.splice(0)) editor.destroy()
})

/** `src` repeated up to 200,000 characters. */
const fill = (src: string) => src.repeat(Math.ceil(200_000 / src.length))

const paragraph = (...content: JSONContent[]): JSONContent => ({
  type: "doc",
  content: [{ type: "paragraph", content }],
})
const bold = (text: string): JSONContent => ({ type: "text", text, marks: [{ type: "bold" }] })
const formula: JSONContent = { type: "inlineMath", attrs: { latex: "x" } }

describe("save cost", () => {
  it.each<[string, string | JSONContent]>([
    ["a comment holding unclosed fences", `<!--\n${fill("```a\n")}-->`],
    ["a comment holding a long backtick run", `<!--\n${fill("`")}x\n-->`],
    ["a bold span holding spaces", paragraph(bold(`a${fill(" ")}b`))],
    ["a bold span holding spaces before a formula", paragraph(bold(`a${fill(" ")}b`), formula)],
    ["a bold span holding non-breaking spaces", paragraph(bold(`a${fill("\u00a0")}b`))],
    ["a code span holding spaces", `\`a${fill(" ")}b\``],
    ["a bold code span holding spaces", `**\`a${fill(" ")}b\`**`],
    [
      "a list item with a code block holding blank lines",
      `- \`\`\`\n  a${fill("\n")}  b\n  \`\`\``,
    ],
    ["a table cell with a code span holding spaces", `|a|\n|-|\n|\`a${fill(" ")}b\`|`],
    ["a table cell with a formula holding spaces", `|a|\n|-|\n|$a${fill(" ")}b$|`],
  ])(
    "saves %s under the bound",
    (_, content) => {
      const editor = open(content)
      expect(fastestMs(() => editorMarkdown(editor))).toBeLessThan(BOUND_MS)
    },
    60_000,
  )
})

describe("long space runs in code", () => {
  const spaces = " ".repeat(1500)

  it.each([
    ["code spans", `\`a${spaces}b${spaces}c\` and \`d${spaces} e\``],
    ["a bold code span", `**\`a${spaces}b\`**`],
  ])("keeps those of %s", (_, md) => {
    expect(editorMarkdown(open(md))).toBe(md)
  })

  it("collapses those of a table cell", () => {
    expect(editorMarkdown(open(`|a|\n|-|\n|\`b${spaces}c\`|`))).toContain("| `b c` |")
  })
})

describe("blank lines", () => {
  const comment = (body: string) => `<!--\n${body}\n-->`
  const save = (md: string) => editorMarkdown(open(md))

  it.each([
    ["a closed fence", "```\na\n\n\n\nb\n```"],
    ["a tilde fence", "~~~py\na\n\n\n\nb\n~~~ \t"],
    ["a fence closed by a shorter run than it opens with", "`````\na\n\n\n\nb\n```"],
    ["a fence that holds a shorter one", "````\n```\na\n\n\n\nb\n````"],
    ["a fence that opens on the closing line of an empty one", "```\n```\n\n\n\nb\n```"],
  ])("are kept in %s", (_, body) => {
    expect(save(comment(body))).toBe(comment(body))
  })

  it.each([
    ["an unclosed fence", "```\na\n\n\n\nb", "```\na\n\nb"],
    ["a fence a longer run does not close", "```\na\n\n\n\nb\n````", "```\na\n\nb\n````"],
    ["a fence another character does not close", "```\na\n\n\n\nb\n~~~", "```\na\n\nb\n~~~"],
    ["a closing line with text on it", "```\na\n\n\n\nb\n``` c", "```\na\n\nb\n``` c"],
    ["the lines after a closed fence", "```\na\n```\n\n\n\nb", "```\na\n```\n\nb"],
  ])("collapse in %s", (_, body, saved) => {
    expect(save(comment(body))).toBe(comment(saved))
  })
})

describe("whitespace runs", () => {
  const run = (length: number) => `a${" ".repeat(length)}b`
  const text = (value: string, mark?: string): JSONContent => ({
    type: "text",
    text: value,
    marks: mark ? [{ type: mark }] : undefined,
  })

  it("keeps a run of 1,000 spaces", () => {
    expect(editorMarkdown(open(paragraph(text(run(1000)))))).toBe(run(1000))
  })

  it("cuts a longer run to 1,000", () => {
    expect(editorMarkdown(open(paragraph(text(run(1500)))))).toBe(run(1000))
  })

  it("never cuts inline code", () => {
    expect(editorMarkdown(open(paragraph(text(run(1500), "code"))))).toBe(`\`${run(1500)}\``)
  })

  it("never cuts a code block", () => {
    const block: JSONContent = {
      type: "doc",
      content: [{ type: "codeBlock", content: [text(run(1500))] }],
    }
    expect(editorMarkdown(open(block))).toBe(`\`\`\`\n${run(1500)}\n\`\`\``)
  })
})
