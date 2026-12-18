/** The shared dialect folder `tests/fixtures/report-markdown`, run through the editor. */
import { describe, expect, it } from "vitest"
import { CHART_NAME } from "./chart-node"
import { editorMarkdown, newReportEditor } from "./editor"
import { ENTITY_REF_NAME } from "./entity-ref-node"
import { readdirSync, readFileSync } from "node:fs"
import { resolve } from "node:path"

// Read with node:fs because `?raw` imports refuse to serve the `@fixtures` alias outside the Vite root.
const DIALECT_DIR = resolve(process.cwd(), "../../tests/fixtures/report-markdown") + "/"
const EXAMPLES_DIR = `${DIALECT_DIR}examples/`
const sources = new Map(
  readdirSync(EXAMPLES_DIR)
    .filter((n) => n.endsWith(".md"))
    .map((n) => [n, readFileSync(EXAMPLES_DIR + n, "utf8")]),
)
const examples = [...sources.keys()].filter((n) => !n.endsWith(".standard.md")).sort()
const expected = JSON.parse(readFileSync(`${DIALECT_DIR}expected.json`, "utf8")) as Record<
  string,
  { refs: [string, string][]; charts: number }
>

// Files end with a newline, the editor's output does not.
const text = (s: string) => s.replace(/\n+$/, "")

function load(md: string) {
  return newReportEditor({ content: md, editable: true })
}

function roundtrip(md: string): string {
  const editor = load(md)
  const out = editorMarkdown(editor)
  editor.destroy()
  return out
}

describe("dialect examples", () => {
  it("lists every example in expected.json", () => {
    expect(examples).toEqual(Object.keys(expected).sort())
  })

  describe.each(examples)("%s", (name) => {
    const source = text(sources.get(name) as string)
    const standard = text(sources.get(name.replace(/\.md$/, ".standard.md")) ?? source)

    it("loads and saves as its standard form", () => {
      expect(roundtrip(source)).toBe(standard)
    })

    it("changes nothing on a second save", () => {
      expect(roundtrip(standard)).toBe(standard)
    })

    it("keeps every other block when a paragraph is appended", () => {
      const editor = load(source)
      const before = editor.getJSON().content ?? []
      editor.commands.insertContentAt(editor.state.doc.content.size, {
        type: "paragraph",
        content: [{ type: "text", text: "x" }],
      })
      const after = editor.getJSON().content ?? []
      expect(editorMarkdown(editor)).toBe(`${standard}\n\nx`)
      expect(after.slice(0, before.length)).toEqual(before)
      expect(after).toHaveLength(before.length + 1)
      editor.destroy()
    })

    it("has the entity refs and charts of expected.json", () => {
      const editor = load(source)
      const refs: [string, string][] = []
      let charts = 0
      editor.state.doc.descendants((node) => {
        if (node.type.name === ENTITY_REF_NAME) {
          refs.push([node.attrs.kind as string, node.attrs.id as string])
        }
        if (node.type.name === CHART_NAME) charts += 1
      })
      editor.destroy()
      expect(refs).toEqual(expected[name].refs)
      expect(charts).toBe(expected[name].charts)
    })
  })
})
