/** Copy, delete and paste through the editor's own clipboard events, for every type the schema has. */
import type { Editor } from "@tiptap/core"
import { afterEach, describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"
import { ENTITY_REF_NAME } from "./entity-ref-node"
import { OPAQUE_NAME } from "./opaque-block"

type EditorOpts = { projectId?: string }

const opened: Editor[] = []

afterEach(() => {
  for (const editor of opened.splice(0)) {
    editor.view.dom.remove()
    editor.destroy()
  }
})

function openEditor(content: string, opts: EditorOpts = {}): Editor {
  const editor = newReportEditor({ content, editable: true, ...opts })
  document.body.append(editor.view.dom)
  opened.push(editor)
  return editor
}

/** The part of `DataTransfer` the editor uses, which jsdom lacks. */
function clipboard(data: Record<string, string> = {}) {
  const store = new Map(Object.entries(data))
  return {
    files: [],
    items: [],
    get types() {
      return [...store.keys()]
    },
    clearData: () => store.clear(),
    setData: (type: string, value: string) => void store.set(type, value),
    getData: (type: string) => store.get(type) ?? "",
  }
}

type Clipboard = ReturnType<typeof clipboard>

function fire(editor: Editor, type: "copy" | "paste", clipboardData: Clipboard): void {
  const event = new Event(type, { bubbles: true, cancelable: true })
  Object.assign(event, { clipboardData })
  editor.view.dom.dispatchEvent(event)
}

function copyAll(editor: Editor): Clipboard {
  const data = clipboard()
  editor.commands.selectAll()
  fire(editor, "copy", data)
  return data
}

function copyDeletePaste(
  md: string,
  opts?: EditorOpts,
): { before: string; empty: string; after: string } {
  const editor = openEditor(md, opts)
  const before = editorMarkdown(editor)
  const data = copyAll(editor)
  editor.commands.deleteSelection()
  const empty = editorMarkdown(editor)
  fire(editor, "paste", data)
  return { before, empty, after: editorMarkdown(editor) }
}

/** The markdown of an empty report after `html` from outside is pasted into it. */
function pasteHtml(html: string): string {
  const editor = openEditor("")
  fire(editor, "paste", clipboard({ "text/html": html }))
  return editorMarkdown(editor)
}

const CHART = '::chart{source="run" id="r1" type="bar"}'

/** Every kind of content as the editor writes it, by name. */
const CASES: Record<string, string> = {
  headings: "# One\n\n## Two\n\n###### Six",
  "a chart with quotes, & and < in its values":
    '::chart{title="a \\"b\\" & <c> &amp; d" source="run" id="r1"}',
  "a chart with an unknown attr": '::chart{source="run" id="007" later="1.50"}',
  "a row of two charts": `:::row\n\n${CHART}\n\n::chart{source="run" id="r2"}\n\n:::`,
  "a chart in a quote": `> ${CHART}`,
  "links to a run, a network and a report":
    'See :run{id="r1"}, :network{id="n1"} and :report{id="p1"} here.',
  "a link with a number-like id": ':run{id="007"}',
  "a table document": '::table{address="table:t1@2" caption="A & B"}',
  "an HTML block": '<div class="a">\n  <b>x</b> &amp; "y"\n</div>',
  "a multi-line comment": "<!-- one\n  two\nthree -->",
  "a footnote with its reference": "Text[^1] here.\n\n[^1]: The *source*.\n\n    More detail.",
  "an image from the web": '![alt](https://example.com/x.png "A title")',
  math: "Inline $x_i^2$ here.\n\n$$\n\\frac{a}{b} < c\n$$",
  "display math in a sentence": "Inside $$a$$ a sentence.",
  "a callout": "> [!WARNING]\n> Mind **this**.\n>\n> - a\n> - b",
  "a quote": "> One.\n>\n> Two.",
  "a table with alignment": "| A   | B   | C   |\n| :-- | :-: | --: |\n| 1   | **2** | 3   |",
  "bullet, numbered and task lists": "- a\n  - b\n\n3. c\n4. d\n\n- [ ] e\n- [x] f\n  - [ ] g",
  "a code block with blank lines": "```python\na = 1\n\n\nb = '*c*'\n```",
  "a code block with info text": "```{python} echo=false\nx = 1\n```",
  "a tilde fence": "~~~md\n```\nx\n```\n~~~",
  "a four-backtick fence": "````md\n```\nx\n```\n````",
  "every mark":
    '**bold** *italic* ~~strike~~ ++under++ ==high== `code` [link](https://e.com "title") \\*text\\*',
  "code in a link": "See [`run.py`](https://e.com) here.",
  "code in bold, italic and strike": "**`x`** *`y`* ~~`z`~~",
  "code in an italic sentence": "*run `x` now*",
  "a link holding bold text and code": "[**a** and `b`](https://e.com)",
  "a divider": "Above.\n\n---\n\nBelow.",
  "a hard line break": "one  \ntwo",
  "a plain line break": "one\ntwo **three\nfour**\n\n- a\n  b\n\n> c\n> d",
  "inline HTML": "H<sub>2</sub>O and <kbd>K</kbd>",
}

const each = Object.entries(CASES)

function expectUnchanged(md: string, opts?: EditorOpts): void {
  const { before, empty, after } = copyDeletePaste(md, opts)
  expect(empty).toBe("")
  expect(after).toBe(before)
}

describe("copy, delete and paste in a report", () => {
  it.each(each)("keeps %s", (_name, md) => {
    expectUnchanged(md)
  })

  it.each(each)("keeps %s between two paragraphs", (_name, md) => {
    expectUnchanged(`Before.\n\n${md}\n\nAfter.`)
  })

  it.each([
    ["a project image", "![alt](figures/x.png)"],
    ["a project image with a title", '![alt](figures/x.png "A title")'],
    ["a path with a space", "![alt](<my figures/x y.png>)"],
    ["an image in a list item", "- one\n\n  ![alt](figures/x.png)"],
    ["an image in a row", ":::row\n\n![alt](figures/x.png)\n\ntext\n\n:::"],
    ["an image with number-like alt and title", '![01](figures/x.png "1.50")'],
    ["a link with a number-like title", '[a](https://e.com "01")'],
    ["a data: image", "![alt](data:image/png;base64,iVBORw0KGgo=)"],
  ])("keeps %s", (_name, md) => {
    expect(copyDeletePaste(md, { projectId: "p1" })).toEqual({ before: md, empty: "", after: md })
  })

  it("copies only the address of an image from the web", () => {
    const html = copyAll(openEditor("![a](https://e.com/x.png)", { projectId: "p1" })).getData(
      "text/html",
    )
    expect(html).toContain('src="https://e.com/x.png"')
    expect(html).not.toContain("data-report-src")
  })

  it("still drops a data: image pasted from outside", () => {
    expect(pasteHtml('<p>a</p><img src="data:image/png;base64,iVBORw0KGgo=">')).toBe("a")
  })

  it("ignores the `data-language` of a code block from a web page", () => {
    const html = '<pre data-language="python"><code>x = 1</code></pre>'
    expect(pasteHtml(html)).toBe("```\nx = 1\n```")
  })

  it("pastes an image into another project by its path", () => {
    const md = '![alt](figures/x.png "A title")'
    const target = openEditor("", { projectId: "p2" })
    fire(target, "paste", copyAll(openEditor(md, { projectId: "p1" })))
    expect(editorMarkdown(target)).toBe(md)
  })

  it("keeps a report holding all of them", () => {
    expectUnchanged(Object.values(CASES).join("\n\nBetween.\n\n"))
  })

  it("has a case for every node and mark of the editor", () => {
    const covered = new Set<string>()
    for (const md of Object.values(CASES)) {
      const { doc } = openEditor(md).state
      covered.add(doc.type.name)
      doc.descendants((node) => {
        covered.add(node.type.name)
        for (const mark of node.marks) covered.add(mark.type.name)
      })
    }
    const { nodes, marks } = openEditor("").schema
    const missing = [...Object.keys(nodes), ...Object.keys(marks)].filter((n) => !covered.has(n))
    expect(missing, "types without a case in CASES").toEqual([])
  })

  it("pastes a report that opened as source as a normal source block", () => {
    const raw = "<div>\n\n\n# x"
    const source = openEditor("")
    source.commands.setContent({
      type: "doc",
      content: [{ type: OPAQUE_NAME, attrs: { raw, wholeBody: true } }],
    })
    const target = openEditor("")
    fire(target, "paste", copyAll(source))
    expect(target.getJSON().content?.[0]).toEqual({
      type: OPAQUE_NAME,
      attrs: { raw, wholeBody: false },
    })
  })

  it.each(["__init__", "**kwargs**", "*.nc and *.csv", "~~x~~", "==x==", "https://e.com/x"])(
    "keeps %s in pasted code as text",
    (code) => {
      expect(pasteHtml(`<p>Use <code>${code}</code> here</p>`)).toBe(`Use \`${code}\` here`)

      const inside = openEditor("`ab`")
      inside.commands.setTextSelection(2)
      fire(inside, "paste", clipboard({ "text/plain": code }))
      expect(editorMarkdown(inside)).toBe(`\`a${code}b\``)
    },
  )

  it.each(["`a **b** c`", "`https://e.com/x`"])("keeps %s in pasted plain text", (text) => {
    const editor = openEditor("")
    fire(editor, "paste", clipboard({ "text/plain": text }))
    expect(editorMarkdown(editor)).toBe(text)
  })

  it.each([
    ["an unknown kind", 'data-kind="planet" data-id="x"'],
    ["no id", 'data-kind="run"'],
    ["an empty id", 'data-kind="run" data-id=""'],
    ["neither", ""],
  ])("drops a pasted link element with %s", (_name, attrs) => {
    expect(pasteHtml(`<p>a<span data-type="${ENTITY_REF_NAME}" ${attrs}></span>b</p>`)).toBe("ab")
  })
})
