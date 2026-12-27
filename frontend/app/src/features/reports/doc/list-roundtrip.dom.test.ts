/** Generated lists of text and blocks, saved and loaded several times over. */
import type { JSONContent } from "@tiptap/core"
import { afterAll, describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"

const SEEDS = 200
const SAVES = 4
const MAX_DEPTH = 3

/** A seeded generator (mulberry32), so a failing seed fails again. */
function random(seed: number) {
  let state = seed
  const next = () => {
    state = (state + 0x6d2b79f5) | 0
    let t = Math.imul(state ^ (state >>> 15), 1 | state)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 2 ** 32
  }
  const below = (n: number) => Math.floor(next() * n)
  return { below, pick: <T>(values: readonly T[]) => values[below(values.length)] }
}
type Random = ReturnType<typeof random>

const TEXTS = [
  "plain words",
  "1. looks numbered",
  "2024. A year",
  "a. looks lettered",
  "- looks bulleted",
  "# looks like a heading",
  "---",
  "[ ] looks like a task",
  "|a| is absolute",
  "costs $5 and *more*",
]
const CODE_LINES = [
  "make run",
  "  indented",
  "",
  "",
  "1. x",
  "2) x",
  "y) x",
  "a. x",
  "- x",
  "# x",
  "> x",
  "| x |",
  "---",
  "$$",
  "~~~",
  "```",
]

const text = (value: string): JSONContent => ({ type: "text", text: value })
const paragraph = (r: Random): JSONContent => ({
  type: "paragraph",
  content:
    r.below(4) === 0
      ? [text(r.pick(TEXTS)), { type: "hardBreak" }, text(r.pick(TEXTS))]
      : r.below(4) === 0
        ? [{ ...text("bold"), marks: [{ type: "bold" }] }, text(" then plain")]
        : [text(r.pick(TEXTS))],
})

const cell = (type: string, value: string): JSONContent => ({
  type,
  content: [{ type: "paragraph", content: [text(value)] }],
})

const LEAVES: Record<string, (r: Random) => JSONContent> = {
  paragraph,
  codeBlock: (r) => {
    const lines = ["start", ...Array.from({ length: r.below(6) }, () => r.pick(CODE_LINES)), "end"]
    // The save widens a fence its text would close, so those start wide.
    const widths = lines.some((line) => /^(?:`|~){3}/.test(line)) ? [4, 5] : [3, 4]
    const fence = r.pick(["`", "~"]).repeat(r.pick(widths))
    return {
      type: "codeBlock",
      attrs: { language: r.pick([null, "bash"]), fence },
      content: [text(lines.join("\n"))],
    }
  },
  heading: (r) => ({ type: "heading", attrs: { level: 1 + r.below(4) }, content: [text("Title")] }),
  horizontalRule: () => ({ type: "horizontalRule" }),
  blockquote: () => ({
    type: "blockquote",
    content: [
      { type: "paragraph", content: [text("quote")] },
      { type: "paragraph", content: [text("more")] },
    ],
  }),
  table: () => ({
    type: "table",
    content: [
      { type: "tableRow", content: [cell("tableHeader", "a"), cell("tableHeader", "b")] },
      { type: "tableRow", content: [cell("tableCell", "1"), cell("tableCell", "2")] },
    ],
  }),
  blockMath: () => ({ type: "blockMath", attrs: { latex: "x = 1" } }),
  opaqueBlock: (r) => ({
    type: "opaqueBlock",
    attrs: { raw: r.pick(['::custom{id="1"}', "<!-- 1. note -->"]) },
  }),
}
const LISTS = ["bulletList", "orderedList", "taskList"]

function list(r: Random, type: string, depth: number): JSONContent {
  const attrs =
    type === "orderedList"
      ? r.pick([{}, {}, { start: 9 }, { start: 3 }, { type: "a" }, { type: "I" }])
      : {}
  const content = Array.from({ length: 1 + r.below(3) }, () => ({
    type: type === "taskList" ? "taskItem" : "listItem",
    content: blocks(r, depth, type === "taskList"),
  }))
  return { type, attrs, content }
}

function blocks(r: Random, depth: number, task: boolean): JSONContent[] {
  const kinds = [...Object.keys(LEAVES), "paragraph", ...(depth < MAX_DEPTH ? LISTS : [])]
  // A task holds one line of text before its blocks.
  const out: JSONContent[] = task ? [{ type: "paragraph", content: [text("a task")] }] : []
  const count = out.length + 1 + r.below(3)
  while (out.length < count) {
    const type = r.pick(kinds)
    // Markdown reads two lists in a row as one.
    if (LISTS.includes(type) && LISTS.includes(out.at(-1)?.type ?? "")) continue
    out.push(LISTS.includes(type) ? list(r, type, depth + 1) : LEAVES[type](r))
  }
  return out
}

describe("generated lists", () => {
  const editor = newReportEditor({ content: "", editable: true })
  afterAll(() => editor.destroy())

  it.each(Array.from({ length: SEEDS }, (_, seed) => seed))(
    "keeps seed %i on every save",
    (seed) => {
      const r = random(seed)
      editor.commands.setContent({
        type: "doc",
        content: [list(r, r.pick(LISTS), 1), { type: "paragraph", content: [text("tail")] }],
      })
      editor.state.doc.check()
      const written = editor.getJSON()
      const saved = editorMarkdown(editor)
      for (let save = 0; save < SAVES; save++) {
        editor.commands.setContent(editorMarkdown(editor), { contentType: "markdown" })
        expect(editor.getJSON(), saved).toEqual(written)
        expect(editorMarkdown(editor)).toBe(saved)
      }
    },
  )
})
