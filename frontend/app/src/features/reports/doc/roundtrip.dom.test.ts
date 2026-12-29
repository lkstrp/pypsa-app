import type { JSONContent } from "@tiptap/core"
import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"
import { ENTITY_REF_NAME } from "./entity-ref-node"
import { CHART_NAME } from "./chart-node"
import { MAX_ROW_DEPTH, ROW_NAME } from "./row-node"
import { OPAQUE_NAME } from "./opaque-block"
import { TABLE_NAME } from "./table-directive-node"

/** The seam every test in this file exercises, markdown in, markdown out. */
function roundtrip(md: string): string {
  const editor = newReportEditor({ content: md, editable: true })
  const out = editorMarkdown(editor)
  editor.destroy()
  return out
}

/** Every text run under `node`, joined as written. */
function plainText(node: JSONContent | undefined): string {
  return node?.text ?? (node?.content ?? []).map(plainText).join("")
}

describe("prose round trip", () => {
  it("headings", () => {
    const md = "## Section\n\n### Subsection"
    expect(roundtrip(md)).toBe(md)
  })

  it("paragraphs", () => {
    const md = "First paragraph.\n\nSecond paragraph."
    expect(roundtrip(md)).toBe(md)
  })

  it("a bullet list", () => {
    const md = "- one\n- two\n- three"
    expect(roundtrip(md)).toBe(md)
  })

  it("an ordered list", () => {
    const md = "1. one\n2. two\n3. three"
    expect(roundtrip(md)).toBe(md)
  })

  it("a GFM table", () => {
    // The table extension pads every cell to a minimum column width, so the fixture is
    // already in that canonical form, round trip is idempotent, not byte-preserving of
    // arbitrary author spacing.
    const md = "| A   | B   |\n| --- | --- |\n| 1   | 2   |"
    expect(roundtrip(md)).toBe(md)
  })

  it.each([
    ["a short delimiter row", "> q\n| `x|y` | 2 |\n|---|\na"],
    ["a heading for a header line", "> q\n# `x|y`\n|-|\na"],
    ["a list item for a header line", "> q\n- `x|y` | 2\n|---|\na"],
  ])("keeps the text under a quote that only looks like a table, %s", (_, md) => {
    const saved = roundtrip(md)
    for (const part of ["x|y", "-", "a"]) expect(saved).toContain(part)
  })

  it("a GFM table with a piped code span below the header only", () => {
    const md = "| A      | B   |\n| ------ | --- |\n| `x\\|y` | 2   |\n| 3      | 4   |"
    expect(roundtrip(md.replaceAll("\\|", "|"))).toBe(md)
  })

  it("a GFM table with a pipe in a code span", () => {
    const md = "| A      | B   |\n| ------ | --- |\n| `x\\|y` | 2   |"
    expect(roundtrip(md)).toBe(md)
  })

  it("nested task lists with text and bullets", () => {
    const md = "- [ ] one\n  more\n  - [x] two\n    - [ ] three\n\n- bullet\n\n- [ ] four"
    expect(roundtrip(md)).toBe(md)
  })

  it("a fenced code block", () => {
    const md = '```python\nprint("hi")\n```'
    expect(roundtrip(md)).toBe(md)
  })

  it.each([
    ["a {python} fence", "```{python}\nx = 1\n```", "{python}"],
    [
      "a {python} fence with trailing info text",
      "```{python} echo=false\nx = 1\n```",
      "{python} echo=false",
    ],
    ["a tilde {python} fence", "~~~{python}\nx = 1\n~~~", "{python}"],
  ])("%s is a plain code block, info string kept", (_name, md, language) => {
    const editor = newReportEditor({ content: md, editable: true })
    const block = editor.getJSON().content?.[0]
    editor.destroy()
    expect(block?.type).toBe("codeBlock")
    expect(block?.attrs?.language).toBe(language)
    expect(roundtrip(md)).toBe(md)
  })

  it("a tilde fence", () => {
    const md = "~~~python\nx = 1\n~~~"
    expect(roundtrip(md)).toBe(md)
  })

  it("a four-backtick fence", () => {
    const md = "````python\nx = 1\n````"
    expect(roundtrip(md)).toBe(md)
  })

  it("a three-backtick fence stays when its body only has an opening-style fence line", () => {
    const md = "```md\n```bash\n```"
    expect(roundtrip(md)).toBe(md)
  })

  it("a tilde fence keeps a run of blank lines in its body", () => {
    const md = "~~~python\nx = 1\n\n\n\ny = 2\n~~~"
    expect(roundtrip(md)).toBe(md)
  })

  it.each([
    '::table{address="table:t1@2" caption="Capacity by carrier"}',
    '::table{caption="Unordered"  address="table:t1"}  ',
  ])("a ::table line, byte for byte: %s", (line) => {
    const md = `Before\n\n${line}\n\nAfter`
    const editor = newReportEditor({ content: md, editable: true })
    const block = editor.getJSON().content?.[1]
    editor.destroy()
    expect(block?.type).toBe(TABLE_NAME)
    expect(roundtrip(md)).toBe(md)
  })

  it("an image", () => {
    const md = "![alt text](https://example.com/img.png)"
    expect(roundtrip(md)).toBe(md)
  })

  it("a relative workdir image keeps its path as written", () => {
    const md = "![caption](figures/x.png)"
    const editor = newReportEditor({ content: md, editable: true, projectId: "p1" })
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("a link", () => {
    const md = "See [the docs](https://example.com) for more."
    expect(roundtrip(md)).toBe(md)
  })

  it.each([
    ["an image address with a space", "![plot](<results/my plot.png>)"],
    ["an image address with a space and a title", '![plot](<results/my plot.png> "A plot")'],
    ["an image title with quotes", '![plot](x.png "say \\"hi\\"")'],
    ["a link address with a space", "[notes](<docs/my notes.md>)"],
    ["a link title with quotes", '[a](x.md "say \\"hi\\"")'],
    ["a link address with an unmatched parenthesis", "[a](<x(1.md>)"],
    ["a formatted link whose address has a space", "[a **b** c](<my x.md>)"],
    ["a link title ending in a backslash", '[a](x.md "c:\\\\")'],
    ["a spaced address ending in a backslash", "[a](<my dir\\\\>)"],
    ["a backslash before punctuation in an address", "[a](x\\\\_y.md)"],
    ["angle brackets in an address", "[a](<x\\<1\\>.md>)"],
    ["a closing parenthesis before an opening one", "[a](<x)y(z.md>)"],
    ["a title on an empty address", '[a](<> "T")'],
    ["a link address with balanced parentheses", "[a](x(1).md)"],
    ["a plain link address with a title", '[a](https://x.org/a_b?c=d&e=f "T")'],
  ])("%s", (_name, md) => {
    const load = (content: string) => {
      const editor = newReportEditor({ content, editable: true })
      const loaded = { json: editor.getJSON(), saved: editorMarkdown(editor) }
      editor.destroy()
      return loaded
    }
    const first = load(md)
    expect(JSON.stringify(first.json)).toMatch(/"type":"(image|link)"/)
    expect(first.saved).toBe(md)
    expect(load(first.saved).json).toEqual(first.json)
  })

  it("bold, italic and inline code", () => {
    const md = "This is **bold**, this is *italic*, this is `code`."
    expect(roundtrip(md)).toBe(md)
  })

  it("a horizontal rule (divider)", () => {
    const md = "Above.\n\n---\n\nBelow."
    expect(roundtrip(md)).toBe(md)
  })
})

describe("a code block whose text holds a fence line", () => {
  const REPORTED = "Run it like this:\n```bash\nsnakemake -j1\n```"
  const LONE = "before\n```\nafter"
  const code = (text: string, attrs: Record<string, string> = {}): JSONContent => ({
    type: "codeBlock",
    attrs: { language: "md", ...attrs },
    content: [{ type: "text", text }],
  })

  /** Node types and text only, the attrs a reload fills in or changes left out. */
  const outline = ({ type, text, content }: JSONContent): JSONContent => ({
    type,
    ...(text !== undefined && { text }),
    ...(content && { content: content.map(outline) }),
  })

  it.each<[string, JSONContent]>([
    ["an inner fence with its closing line", code(REPORTED)],
    ["a lone three-backtick line", code(LONE)],
    ["an indented three-backtick line", code("before\n  ```\nafter")],
    ["a four-backtick line", code("before\n````\nafter")],
    ["a line of backticks then tildes", code("before\n```~~~\nafter")],
    ["a tilde line in a tilde block", code("before\n~~~\nafter", { fence: "~~~" })],
    ["a lone line before a run of blank lines", code("before\n```\n\n\n\nafter")],
    ["a blockquote", { type: "blockquote", content: [code(REPORTED)] }],
    [
      "a list item",
      {
        type: "bulletList",
        content: [
          {
            type: "listItem",
            content: [
              { type: "paragraph", content: [{ type: "text", text: "item" }] },
              code(REPORTED),
            ],
          },
        ],
      },
    ],
    ["a callout", { type: "calloutNode", attrs: { kind: "note" }, content: [code(LONE)] }],
    ["a row", { type: "rowContainer", content: [code(LONE)] }],
  ])("%s survives save and reload", (_name, node) => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.commands.setContent({ type: "doc", content: [node] }, { contentType: "json" })
    const saved = editorMarkdown(editor)
    editor.destroy()

    const reloaded = newReportEditor({ content: saved, editable: true })
    const blocks = reloaded.getJSON().content?.map(outline)
    const savedAgain = editorMarkdown(reloaded)
    reloaded.destroy()

    expect(blocks).toEqual([outline(node)])
    expect(savedAgain).toBe(saved)
  })
})

describe("a list item that starts with a block", () => {
  /** Loads `md`, saves it and loads the result, so a consistently wrong parse still shows. */
  function saveAndReload(md: string) {
    const first = newReportEditor({ content: md, editable: true })
    const loaded = first.getJSON()
    const saved = editorMarkdown(first)
    first.destroy()
    const second = newReportEditor({ content: saved, editable: true })
    const reloaded = second.getJSON()
    second.destroy()
    return { loaded, saved, reloaded }
  }

  const at = (doc: JSONContent, path: number[]) =>
    path.reduce<JSONContent | undefined>((node, index) => node?.content?.[index], doc)

  it.each<[string, string, number[], string, string]>([
    [
      "numbered code",
      "1. ```bash\n   make run\n   make test\n   ```\n2. done",
      [0, 0, 0],
      "codeBlock",
      "make run\nmake test",
    ],
    ["bulleted code", "- ```\n  code\n  ```", [0, 0, 0], "codeBlock", "code"],
    ["a bulleted table", "- | a |\n  | - |\n  | 1 |", [0, 0, 0], "table", "a1"],
    ["a bulleted quote", "- > quote\n  > two", [0, 0, 0], "blockquote", "quote\ntwo"],
    ["a numbered quote", "1. > quote\n   > two\n2. b", [0, 0, 0], "blockquote", "quote\ntwo"],
    ["a numbered table", "1. | a |\n   | - |\n   | 1 |\n2. b", [0, 0, 0], "table", "a1"],
    ["code under a wide marker", "10. ```\n    code\n    ```", [0, 0, 0], "codeBlock", "code"],
    [
      "code before a paragraph",
      "- ```\n  code\n  ```\n\n  after\n- b",
      [0, 0, 0],
      "codeBlock",
      "code",
    ],
    [
      "code holding a blank line",
      "1. ```\n   a\n\n     b\n   ```\n2. z",
      [0, 0, 0],
      "codeBlock",
      "a\n\n  b",
    ],
    [
      "code in a nested bullet",
      "- a\n  - ```\n    code\n    ```\n- b",
      [0, 0, 1, 0, 0],
      "codeBlock",
      "code",
    ],
    ["a list", "- - a\n  - b\n- c", [0, 0, 0], "bulletList", "ab"],
    [
      "code that reads like list items",
      "1. ```\n   1. x\n   2. y\n   ```\n2. z",
      [0, 0, 0],
      "codeBlock",
      "1. x\n2. y",
    ],
    [
      "code holding two blank lines in a row",
      "1. ```\n   a\n\n\n   b\n   ```\n2. z",
      [0, 0, 0],
      "codeBlock",
      "a\n\n\nb",
    ],
    ["a table before text", "- | a |\n  | - |\n  | 1 |\n\n  after\n- z", [0, 0, 0], "table", "a1"],
    [
      "code in a bullet on a numbered line",
      "1. - ```\n     x\n     ```\n   - y\n2. z",
      [0, 0, 0, 0, 0],
      "codeBlock",
      "x",
    ],
    [
      "code in a numbered item on a numbered line",
      "1. 1. ```\n      x\n      ```\n   2. y\n2. z",
      [0, 0, 0, 0, 0],
      "codeBlock",
      "x",
    ],
    ["a numbered formula", "1. $$\n   x\n   $$\n2. z", [0, 0, 0], "blockMath", ""],
    ["a numbered heading", "1. ## a\n2. z", [0, 0, 0], "heading", "a"],
    ["a numbered divider", "1. ---\n2. z", [0, 0, 0], "horizontalRule", ""],
    ["a bullet on a numbered line", "1. - a\n2. z", [0, 0, 0], "bulletList", "a"],
    ["a numbered item on a numbered line", "1. 1. a\n2. z", [0, 0, 0], "orderedList", "a"],
    ["a numbered item in a bullet", "- 1. a\n- z", [0, 0, 0], "orderedList", "a"],
    ["a numbered list in a bullet", "- 1. a\n  2. b\n- z", [0, 0, 0], "orderedList", "ab"],
    ["a lettered list in a bullet", "-\n  a. x\n- z", [0, 0, 0], "orderedList", "x"],
    ["a bulleted divider", "- ***\n- z", [0, 0, 0], "horizontalRule", ""],
    [
      "code with a lettered line",
      "1. ```\n   y) a\n   a. b\n   ```\n2. z",
      [0, 0, 0],
      "codeBlock",
      "y) a\na. b",
    ],
    ["code in a lettered item", "a. ```\n   x\n   ```\nb. z", [0, 0, 0], "codeBlock", "x"],
    [
      "code with a tab",
      "1. ```\n   all:\n   \tmake\n   ```\n2. z",
      [0, 0, 0],
      "codeBlock",
      "all:\n\tmake",
    ],
    [
      "code below text",
      "1. a\n   ```\n   x\n     y\n   ```\n2. z",
      [0, 0, 1],
      "codeBlock",
      "x\n  y",
    ],
    ["a divider below text", "1. a\n\n   ---\n2. z", [0, 0, 1], "horizontalRule", ""],
    ["an empty bullet below text", "1. a\n   - \n2. z", [0, 0, 1], "bulletList", ""],
  ])("keeps %s in its item", (_name, md, path, type, text) => {
    const { loaded, reloaded } = saveAndReload(md)
    const block = at(loaded, path)
    expect(block?.type).toBe(type)
    expect(plainText(block)).toBe(text)
    expect(reloaded).toEqual(loaded)
  })

  it("keeps inline marks in the tight items beside it", () => {
    const md = "1. **a**\n2. ```\n   code\n   ```\n3. z"
    const { loaded, saved } = saveAndReload(md)
    expect(at(loaded, [0, 0, 0, 0])).toEqual({ type: "text", text: "a", marks: [{ type: "bold" }] })
    expect(saved).toBe(md)
  })

  it.each([
    ["tight", "1. [ ] foo **b**\n2. ```\n   code\n   ```"],
    ["loose", "1. [ ] foo **b**\n\n2. ```\n   code\n   ```"],
  ])("keeps the literal brackets of a %s numbered item beside it", (_name, md) => {
    const { loaded, reloaded } = saveAndReload(md)
    expect(plainText(at(loaded, [0, 0]))).toBe("[ ] foo b")
    expect(reloaded).toEqual(loaded)
  })

  it.each([
    ["a name", "- A. Smith\n- z", "A. Smith"],
    ["a title", "- Dr. Smith wrote\n- z", "Dr. Smith wrote"],
    ["a place", "1. St. Louis\n2. Mt. Hood", "St. Louis"],
    ["a year", "- 2024\\. A year\n- z", "2024. A year"],
    ["a hash", "1. \\# one\n2. z", "# one"],
  ])("keeps %s that starts an item as text", (_name, md, text) => {
    const { loaded, saved } = saveAndReload(md)
    expect(at(loaded, [0, 0, 0])?.type).toBe("paragraph")
    expect(plainText(at(loaded, [0, 0, 0]))).toBe(text)
    expect(saved).toBe(md)
  })

  it("loads a table right below a numbered item as a table", () => {
    const { loaded, reloaded } = saveAndReload("1. a\n| t | u |\n| - | - |\n| 1 | 2 |")
    expect(plainText(at(loaded, [0]))).toBe("a")
    expect(at(loaded, [1])?.type).toBe("table")
    expect(reloaded).toEqual(loaded)
  })

  it("keeps a lone lettered item below a task a list", () => {
    const { loaded, reloaded } = saveAndReload("- [ ] task\n  A. one\n     - sub")
    expect(at(loaded, [0, 0, 1])).toMatchObject({ type: "orderedList", attrs: { type: "A" } })
    expect(at(loaded, [0, 0, 1, 0, 1])?.type).toBe("bulletList")
    expect(reloaded).toEqual(loaded)
  })

  it("keeps the code of a numbered step unchanged over several saves", () => {
    const md = "1. Run this\n   ```bash\n   make run\n   ```\n2. done"
    let saved = md
    for (let save = 0; save < 3; save++) saved = roundtrip(saved)
    expect(saved).toBe(md)
  })

  it.each([
    ["bullet", "- alpha"],
    ["numbered item", "1. alpha"],
  ])("leaves `[ ] ` typed at the start of a %s as text", (_name, md) => {
    const editor = newReportEditor({ content: md, editable: true })
    editor.commands.insertContentAt(3, "[ ]")
    editor.view.someProp("handleTextInput", (type) =>
      type(editor.view, 6, 6, " ", () => editor.state.tr),
    )
    const doc = editor.getJSON()
    editor.destroy()
    expect(at(doc, [0, 0])?.content).toHaveLength(1)
    expect(at(doc, [0, 0, 0])?.type).toBe("paragraph")
  })

  it("starts a task list at `[ ] ` typed outside a list", () => {
    const editor = newReportEditor({ content: "[ ]alpha", editable: true })
    editor.view.someProp("handleTextInput", (type) =>
      type(editor.view, 4, 4, " ", () => editor.state.tr),
    )
    const doc = editor.getJSON()
    editor.destroy()
    expect(at(doc, [0])?.type).toBe("taskList")
  })

  it("leaves a roman list around a numbered code item a list", () => {
    const { loaded } = saveAndReload("i. a\nii. b\n   1. ```\n      code\n      ```\niii. c")
    expect(loaded.content?.[0]).toMatchObject({ type: "orderedList", attrs: { type: "i" } })
    expect(loaded.content?.[0].content).toHaveLength(3)
  })

  it("leaves an item that opens with a pipe but holds no table a paragraph", () => {
    const { loaded, reloaded } = saveAndReload("1. |a| is absolute\n2. b")
    expect(at(loaded, [0, 0, 0])).toMatchObject({
      type: "paragraph",
      content: [{ type: "text", text: "|a| is absolute" }],
    })
    expect(reloaded).toEqual(loaded)
  })

  it.each([
    ["a fence", "1. ```bash\n  make run\n  ```\n2. Check the output\n\nTail"],
    ["a nested fence", "1. a\n   1. ```\n     make run\n     ```\n   2. Check the output\n\nTail"],
    [
      "a fence after text",
      "1. ```\n   x\n   ```\n2. a\n\n  ```\n  make run\n  ```\n3. Check the output\n\nTail",
    ],
  ])("keeps the text after %s indented less than its item", (_name, md) => {
    const { saved } = saveAndReload(md)
    expect(saved).toContain("make run")
    expect(saved).toContain("Check the output")
    expect(saved).toMatch(/^Tail$/m)
  })

  it("keeps a fence indented one space more than its item", () => {
    const { loaded, reloaded } = saveAndReload("1. |a| is abs\n2. b\n    ```\n    code\n    ```")
    expect(at(loaded, [0, 1, 1])?.type).toBe("codeBlock")
    expect(plainText(at(loaded, [0, 1, 1]))).toBe("code")
    expect(reloaded).toEqual(loaded)
  })

  it("keeps a bullet nested that is indented less than its numbered item", () => {
    const { loaded } = saveAndReload("1. |a| is abs\n  - sub\n2. b")
    expect(loaded.content?.[0].content).toHaveLength(2)
    expect(plainText(at(loaded, [0, 0, 1]))).toBe("sub")
  })

  it.each([
    ["numbered", "1. ```\n   code\n   ```\n2. tail"],
    ["bulleted", "- ```\n  code\n  ```\n- tail"],
  ])("lets the item after a %s code block be nested in it", (_name, md) => {
    const editor = newReportEditor({ content: md, editable: true })
    editor.commands.setTextSelection(editor.state.doc.content.size - 4)
    expect(editor.commands.sinkListItem("listItem")).toBe(true)
    const doc = editor.getJSON()
    editor.destroy()
    expect(at(doc, [0, 0, 0])?.type).toBe("codeBlock")
    expect(plainText(at(doc, [0, 0, 1]))).toBe("tail")
  })

  it.each([
    ["starts with it", "- ```\n  alphabeta\n  ```\n- z"],
    ["holds it after text", "- t\n  ```\n  alphabeta\n  ```\n- z"],
  ])("adds a line on Enter in the code of an item that %s", (_name, md) => {
    const editor = newReportEditor({ content: md, editable: true })
    let start = 0
    editor.state.doc.descendants((node, pos) => {
      if (node.text === "alphabeta") start = pos
    })
    editor.commands.setTextSelection(start + "alpha".length)
    editor.commands.keyboardShortcut("Enter")
    const out = editorMarkdown(editor)
    editor.destroy()
    expect(out).toBe(md.replace("alphabeta", "alpha\n  beta"))
  })

  it.each([
    ["bullet", "- alpha\n- beta", "- [ ] alpha\n\n- beta"],
    ["numbered item", "1. alpha\n2. beta", "- [ ] alpha\n\n1. beta"],
  ])("converts a %s to a task instead of nesting it", (_name, md, expected) => {
    const editor = newReportEditor({ content: md, editable: true })
    editor.commands.setTextSelection(4)
    editor.commands.toggleTaskList()
    const out = editorMarkdown(editor)
    editor.destroy()
    expect(out).toBe(expected)
  })

  it.each([
    ["code", "1. ```bash\n   make run\n   ```\n2. done"],
    ["a quote", "- > quote\n  > two\n- b"],
  ])("leaves %s unchanged when text after the list is edited", (_name, list) => {
    const editor = newReportEditor({ content: `${list}\n\ntail`, editable: true })
    editor.commands.insertContentAt(editor.state.doc.content.size - 1, " EDITED")
    const out = editorMarkdown(editor)
    editor.destroy()
    expect(out).toBe(`${list}\n\ntail EDITED`)
  })
})

describe("callouts", () => {
  const kinds = ["NOTE", "TIP", "IMPORTANT", "WARNING", "CAUTION"]

  for (const kind of kinds) {
    it(`round trips a ${kind} callout`, () => {
      const md = `> [!${kind}]\n> Some callout body text.`
      expect(roundtrip(md)).toBe(md)
    })
  }

  it("still round trips a plain blockquote (not an alert)", () => {
    const md = "> Just a quote, no marker."
    expect(roundtrip(md)).toBe(md)
  })
})

describe("retired directives", () => {
  /** `::plot` and `::figure` no longer have nodes, so an old report keeps its lines
   *  byte-identical through the opaque fallback instead of losing them. */
  it.each([
    '::plot{kind="capacity" network="base"}',
    '::figure{id="fig-1" width="1/2" title="A figure"}',
  ])("round trips %s as an unknown directive", (md) => {
    expect(roundtrip(md)).toBe(md)
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0]?.type).toBe(OPAQUE_NAME)
    editor.destroy()
  })
})

describe("chart directive", () => {
  it("round trips a special source without a form", () => {
    const md = `::chart{source="cost_treemap" networks='["a.record"]'}`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a network path holding } and a quote", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a}b\\'c.record"]'}`
    expect(roundtrip(md)).toBe(md)
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0]?.attrs?.networks).toBe(`["a}b'c.record"]`)
    editor.destroy()
  })

  it("round trips every frame attr and an unknown brace attr", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a.record"]' query='{"metric":"x"}' title="T" subtitle="S" caption="C" credit="Src" width="1/2" note="n"}`
    expect(roundtrip(md)).toBe(md)
  })

  it("parses into a chart node, not the unknown fallback", () => {
    const editor = newReportEditor({
      content: '::chart{source="statistics" networks=\'["a"]\'}',
      editable: true,
    })
    const node = editor.getJSON().content?.[0]
    expect(node?.type).toBe(CHART_NAME)
    expect(node?.attrs?.source).toBe("statistics")
    expect(node?.attrs?.networks).toBe('["a"]')
    editor.destroy()
  })
})

describe("entity references", () => {
  const RUN_ID = "11111111-1111-4111-8111-111111111111"
  const NETWORK_ID = "22222222-2222-4222-8222-222222222222"
  const REPORT_ID = "33333333-3333-4333-8333-333333333333"

  /** The `entityRef` nodes in a parsed document, for asserting a directive stayed literal
   *  text instead of becoming a node. */
  function entityRefNodes(md: string): unknown[] {
    const editor = newReportEditor({ content: md, editable: true })
    const nodes: unknown[] = []
    editor.state.doc.descendants((node) => {
      if (node.type.name === ENTITY_REF_NAME) nodes.push(node)
    })
    editor.destroy()
    return nodes
  }

  it("round trips a run reference inline", () => {
    const md = `Capacities from :run{id="${RUN_ID}"} on the grid.`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a network reference inline", () => {
    const md = `See :network{id="${NETWORK_ID}"} for details.`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a report reference inline", () => {
    const md = `Based on :report{id="${REPORT_ID}"}.`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips two references in one paragraph", () => {
    const md = `Compare :run{id="${RUN_ID}"} against :run{id="${NETWORK_ID}"}.`
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips a reference inside a bullet", () => {
    const md = `- See :run{id="${RUN_ID}"} for the numbers.`
    expect(roundtrip(md)).toBe(md)
  })

  it("leaves an id-less run reference as literal text", () => {
    const md = ":run{}"
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("leaves an unrecognized single-colon directive as literal text", () => {
    const md = ':task{id="x"}'
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("leaves a reference without an id attribute as literal text", () => {
    const md = ':run{other="x"}'
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("re-quotes a bare id on save", () => {
    expect(roundtrip(`:run{id=${RUN_ID}}`)).toBe(`:run{id="${RUN_ID}"}`)
  })

  it("leaves a reference inside a code span literal", () => {
    const md = '`:run{id="x"}`'
    expect(roundtrip(md)).toBe(md)
    expect(entityRefNodes(md)).toHaveLength(0)
  })

  it("round trips an id holding a quote and a backslash", () => {
    const md = `:network{id='a"b\\\\c'}`
    expect(roundtrip(md)).toBe(md)
    const editor = newReportEditor({ content: md, editable: true })
    const ids: unknown[] = []
    editor.state.doc.descendants((node) => {
      if (node.type.name === ENTITY_REF_NAME) ids.push(node.attrs.id)
    })
    editor.destroy()
    expect(ids).toEqual(['a"b\\c'])
  })

  it("saves a bare-value chart attr quoted", () => {
    expect(roundtrip("::chart{title=x}")).toBe('::chart{title="x"}')
  })
})

describe("directive paste", () => {
  it("becomes a chart node when a chart directive line is pasted", () => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.view.pasteText('::chart{source="statistics"}')
    const node = editor.getJSON().content?.[0]
    expect(node?.type).toBe(CHART_NAME)
    expect(node?.attrs?.source).toBe("statistics")
    editor.destroy()
  })

  it("leaves a plain sentence as a paragraph", () => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.view.pasteText("Just a plain sentence.")
    const node = editor.getJSON().content?.[0]
    expect(node?.type).toBe("paragraph")
    editor.destroy()
  })

  /** Regression: the PasteRule matcher only ever sees the pasted substring, not the whole
   *  paragraph, so a naive `^...$` match would fire mid-sentence too and split the
   *  surrounding prose around a new block node. It must stay plain text unless the paste
   *  replaces a whole block's content. */
  it("stays plain text when a directive is pasted alongside other prose in the same paragraph", () => {
    const editor = newReportEditor({ content: "start end", editable: true })
    // Doc position 1 is the start of the paragraph's text content; "start " is 6 characters,
    // so 7 lands the cursor right before "end".
    editor.commands.setTextSelection(1 + 6)
    editor.view.pasteText('::chart{source="statistics"}')

    const content = editor.getJSON().content
    expect(content).toHaveLength(1)
    expect(content?.[0].type).toBe("paragraph")
    const text = (content?.[0].content ?? []).map((n) => ("text" in n ? n.text : "")).join("")
    expect(text).toBe('start ::chart{source="statistics"}end')
    editor.destroy()
  })
})

describe("row container", () => {
  it("round trips two children without widths", () => {
    const md = ':::row\n\n::chart{source="statistics"}\n\n::chart{source="statistics"}\n\n:::'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips two children with widths", () => {
    const md =
      ':::row\n\n::chart{source="statistics" width="1/2"}\n\n::chart{source="statistics" width="1/2"}\n\n:::'
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips nested prose inside a row", () => {
    const md = ":::row\n\nSome prose inside the row.\n\nAnother paragraph.\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  /** A row of two genuinely empty paragraphs, what the slash menu's Row item inserts.
   *  Checks both columns survive a save/reload round trip. */
  function rowColumnsAfterSaveReload(children: object[]): unknown[] | undefined {
    const editor = newReportEditor({ content: "", editable: true })
    editor.commands.insertContentAt(0, { type: ROW_NAME, content: children })
    const saved = editorMarkdown(editor)
    editor.destroy()

    const reloaded = newReportEditor({ content: saved, editable: true })
    const row = reloaded.getJSON().content?.find((node) => node.type === ROW_NAME)
    reloaded.destroy()
    return row?.content
  }

  it("keeps both columns when a slash-inserted row's two children are both empty", () => {
    const content = rowColumnsAfterSaveReload([{ type: "paragraph" }, { type: "paragraph" }])
    expect(content).toHaveLength(2)
    expect(content?.[0]).toEqual({ type: "paragraph" })
    expect(content?.[1]).toEqual({ type: "paragraph" })
  })

  it("keeps both columns when only one of the two children is empty", () => {
    const content = rowColumnsAfterSaveReload([
      { type: "paragraph", content: [{ type: "text", text: "a" }] },
      { type: "paragraph" },
    ])
    expect(content).toHaveLength(2)
    expect(content?.[1]).toEqual({ type: "paragraph" })
  })

  it("keeps both columns when the empty one is a heading, not a paragraph", () => {
    const content = rowColumnsAfterSaveReload([
      { type: "heading", attrs: { level: 2 } },
      { type: "paragraph", content: [{ type: "text", text: "a" }] },
    ])
    expect(content).toHaveLength(2)
    expect(content?.[0]).toEqual({ type: "heading", attrs: { level: 2 } })
  })
})

describe("unknown directives", () => {
  it("preserves an unknown leaf directive verbatim", () => {
    const md = '::widget{name="thing" flag=raw}'
    expect(roundtrip(md)).toBe(md)
  })

  it("preserves an unknown leaf directive with no attrs", () => {
    const md = "::widget"
    expect(roundtrip(md)).toBe(md)
  })
})

describe("heading levels beyond H2/H3", () => {
  it("round trips an H1", () => {
    const md = "# Title"
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips an H4", () => {
    const md = "#### Detail"
    expect(roundtrip(md)).toBe(md)
  })

  it("renders an H5 heading as an actual h5, not h1", () => {
    const editor = newReportEditor({ content: "##### five", editable: true })
    expect(editor.getHTML()).toContain("<h5")
    editor.destroy()
  })
})

describe("html comment lines", () => {
  it("round trips both alongside prose, byte-identical", () => {
    const md = [
      "## Report",
      "",
      "<!-- refs: targets.csv abc -->",
      "",
      "Intro paragraph.",
      "",
      '<!-- z:extra reason="x" -->',
    ].join("\n")
    expect(roundtrip(md)).toBe(md)
  })
})

describe("fidelity regressions (review findings)", () => {
  it("a table inside a row does not grow on repeated saves", () => {
    const md = ":::row\n\n| A   | B   |\n| --- | --- |\n| 1   | 2   |\n\n:::"
    const once = roundtrip(md)
    expect(once).toBe(md)
    expect(roundtrip(once)).toBe(once)
  })

  it("a table mid-document reaches a fixed point after one save", () => {
    const md = "Above.\n\n| A   | B   |\n| --- | --- |\n| 1   | 2   |\n\nBelow."
    const once = roundtrip(md)
    expect(roundtrip(once)).toBe(once)
  })

  it("a fenced code block containing ::: inside a row is not treated as the closing marker", () => {
    const md = ":::row\n\n```text\n:::\n```\n\nAfter the fence.\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("a fenced code block with two consecutive blank lines inside a row round trips byte-stable", () => {
    const md = ":::row\n\n```text\nline1\n\n\nline2\n```\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("a ~~~ fence containing ::: inside a row survives", () => {
    const md = ":::row\n\n~~~text\n:::\n~~~\n\nAfter the fence.\n\n:::"
    const editor = newReportEditor({ content: md, editable: true })
    const row = editor.getJSON().content?.[0]
    expect(row?.type).toBe("rowContainer")
    const types = (row?.content ?? []).map((child) => child.type)
    expect(types).toContain("codeBlock")
    expect(types).toContain("paragraph")
    editor.destroy()
  })

  it("a stray '::: junk' line inside a row does not close it early", () => {
    const md = ":::row\n\n::: junk not a real close\n\nprose\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("a line with four colons does not corrupt container scanning", () => {
    const md = ":::row\n\n:::: not a real marker\n\nprose\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("a directive attr value with an escaped newline round trips with the real newline in the node", () => {
    const md = '::chart{source="statistics" title="line1\\nline2"}'
    const editor = newReportEditor({ content: md, editable: true })
    const chartNode = editor.getJSON().content?.[0]
    expect(chartNode?.attrs?.title).toBe("line1\nline2")
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("a facet attr reaches the node and round trips", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a.record"]' facet="network"}`
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0].attrs?.facet).toBe("network")
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("fold and marks attrs reach the node and round trip", () => {
    const md = `::chart{source="statistics" form="duration_curve" networks='["a.record"]' fold="3" marks='{"mean":true}'}`
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0].attrs?.fold).toBe("3")
    expect(editor.getJSON().content?.[0].attrs?.marks).toBe('{"mean":true}')
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("style and echarts attrs reach the node and round trip", () => {
    const md = `::chart{source="statistics" form="bar" networks='["a.record"]' style='{"legend":"right"}' echarts='{"animation":false}'}`
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getJSON().content?.[0].attrs?.style).toBe('{"legend":"right"}')
    expect(editor.getJSON().content?.[0].attrs?.echarts).toBe('{"animation":false}')
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it("attr values with quotes and backslashes round trip through the editor", () => {
    const md = `::chart{source="statistics" title='say "hi"' caption="a\\\\b"}`
    expect(roundtrip(md)).toBe(md)
  })

  it("a row nested inside a row round trips", () => {
    const md = ":::row\n\n:::row\n\nInner prose.\n\n:::\n\nOuter prose.\n\n:::"
    expect(roundtrip(md)).toBe(md)
  })

  it("round trips rows nested to the depth cap", () => {
    let md = "Leaf."
    for (let i = 0; i < MAX_ROW_DEPTH; i++) md = `:::row\n\n${md}\n\n:::`
    expect(roundtrip(md)).toBe(md)
  })

  it("keeps rows nested past the cap as one opaque block, written back verbatim", () => {
    let md = "Leaf."
    for (let i = 0; i < 2000; i++) md = `:::row\n\n${md}\n\n:::`
    const start = performance.now()
    const editor = newReportEditor({ content: md, editable: true })
    const out = editorMarkdown(editor)
    editor.destroy()
    expect(performance.now() - start).toBeLessThan(3000)
    expect(out).toBe(md)
  })

  it("CRLF input round trips as LF", () => {
    const md = "## Heading\r\n\r\nParagraph one.\r\n\r\nParagraph two."
    const expected = "## Heading\n\nParagraph one.\n\nParagraph two."
    expect(roundtrip(md)).toBe(expected)
  })

  it("an empty row reaches a fixed point", () => {
    const md = ":::row\n\n:::"
    const once = roundtrip(md)
    expect(roundtrip(once)).toBe(once)
  })

  it("an empty callout reaches a fixed point", () => {
    const md = "> [!NOTE]"
    const once = roundtrip(md)
    expect(roundtrip(once)).toBe(once)
  })

  it("a mixed document is idempotent across repeated saves", () => {
    const md = [
      "## Report",
      "",
      "Intro paragraph.",
      "",
      "> [!WARNING]",
      "> Careful.",
      "",
      ":::row",
      "",
      '::chart{source="statistics" width="1/2"}',
      "",
      '::chart{source="statistics" width="1/2"}',
      "",
      ":::",
      "",
      "| A   | B   |",
      "| --- | --- |",
      "| 1   | 2   |",
    ].join("\n")
    const once = roundtrip(md)
    const twice = roundtrip(once)
    expect(twice).toBe(once)
  })
})

describe("task lists", () => {
  it.each([
    ["unchecked and checked items", "- [ ] todo\n- [x] done"],
    ["a nested list", "- [ ] a\n  - [x] b\n- [ ] c"],
    ["a task list next to a bullet list", "- [ ] t\n\n- b"],
    ["a task list after a paragraph", "Hello body\n\n- [ ] todo\n- [x] done"],
  ])("%s come back byte-identical", (_name, md) => {
    expect(roundtrip(md)).toBe(md)
  })

  it("a task item and a bullet in one list keep both and reach a fixed point", () => {
    const once = roundtrip("- plain\n- [ ] task")
    expect(once).toContain("- plain")
    expect(once).toContain("- [ ] task")
    expect(roundtrip(once)).toBe(once)
  })

  function toggle(editor: ReturnType<typeof newReportEditor>, checked: boolean) {
    const box = editor.view.dom.querySelector<HTMLInputElement>(
      'li[data-type="taskItem"] input[type=checkbox]',
    )!
    box.checked = checked
    box.dispatchEvent(new Event("change", { bubbles: true }))
    return box
  }

  it("toggling a checkbox in an editable editor flips the markdown", () => {
    const editor = newReportEditor({ content: "- [ ] todo", editable: true })
    toggle(editor, true)
    expect(editorMarkdown(editor)).toBe("- [x] todo")
    toggle(editor, false)
    expect(editorMarkdown(editor)).toBe("- [ ] todo")
    editor.destroy()
  })

  it("a read-only editor does not toggle", () => {
    const editor = newReportEditor({ content: "- [ ] todo", editable: false })
    const box = toggle(editor, true)
    expect(editorMarkdown(editor)).toBe("- [ ] todo")
    expect(box.checked).toBe(false)
    editor.destroy()
  })
})

describe("footnote references", () => {
  it.each([
    ["a reference in a sentence", "Term[^1] in a sentence."],
    ["two references in one paragraph", "A[^1] and B[^2] here."],
    ["a text label", "Term[^note] here."],
    ["a reference in a bullet", "- item[^1]"],
    ["a reference followed by a definition", "Term[^1]\n\n[^1]: Footnote text"],
  ])("%s comes back byte-identical", (_name, md) => {
    expect(roundtrip(md)).toBe(md)
  })

  it("keeps a code span with a reference as a code span", () => {
    const editor = newReportEditor({ content: "`a [^1] b`", editable: true })
    expect(editor.view.dom.querySelector('[data-type="opaqueInline"]')).toBeNull()
    expect(editor.view.dom.querySelector("code")).not.toBeNull()
    expect(editorMarkdown(editor)).toBe("`a [^1] b`")
    editor.destroy()
  })

  it("keeps a fenced block with a reference as a code block", () => {
    const md = "```\n[^1]\n```"
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.view.dom.querySelector('[data-type="opaqueInline"]')).toBeNull()
    expect(editor.view.dom.querySelector("pre")).not.toBeNull()
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
  })

  it.each(["[^]", "[^a b]"])("%s stays literal text", (md) => {
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.view.dom.querySelector('[data-type="opaqueInline"]')).toBeNull()
    editor.destroy()
    expect(roundtrip(md)).toBe(md.replace(/[[\]]/g, "\\$&"))
  })

  it.each([
    ["a footnote reference", "Term[^1] x"],
    ["an inline HTML chip", "a <kbd>Ctrl</kbd> b"],
  ])("keeps %s exact when its rendered HTML is pasted back", (_name, md) => {
    const source = newReportEditor({ content: md, editable: true })
    const html = source.getHTML()
    source.destroy()
    const target = newReportEditor({ content: "", editable: true })
    target.commands.insertContent(html, { parseOptions: { preserveWhitespace: false } })
    expect(editorMarkdown(target)).toBe(md)
    target.destroy()
  })

  it("keeps a bold span holding a reference byte-identical", () => {
    expect(roundtrip("**Term[^1]**")).toBe("**Term[^1]**")
  })
})

describe("a block marker at the start of a paragraph stays text", () => {
  const reload = (content: string | JSONContent) => {
    const editor = newReportEditor({ content: "", editable: true })
    if (typeof content === "string")
      editor.commands.setContent(content, { contentType: "markdown" })
    else editor.commands.setContent(content)
    const out = { json: editor.getJSON(), markdown: editorMarkdown(editor) }
    editor.destroy()
    return out
  }
  const text = (t: string, mark?: string): JSONContent => ({
    type: "text",
    text: t,
    ...(mark && { marks: [{ type: mark }] }),
  })
  const doc = (...content: JSONContent[]): JSONContent => ({
    type: "doc",
    content: [{ type: "paragraph", content }],
  })

  it.each([
    ["an ordered marker", "2030\\. The year coal ends."],
    ["an ordered marker with a parenthesis", "1990\\) was the base year"],
    ["a heading marker", "\\# of buses is 5"],
    ["a dash", "\\- 5 GW is the change"],
    ["a plus", "\\+ 5 GW"],
    ["a rule", "\\---"],
    ["a lone heading marker", "\\#"],
    ["a lone dash", "\\-"],
    ["a lone ordered marker", "1\\."],
    ["in a list item", "- 2030\\. in a list"],
    ["two dashes in a bullet", "- \\--"],
    ["in a quote", "> \\# in a quote"],
    ["in a callout", "> [!NOTE]\n> \\- in a callout"],
    ["an abbreviation the editor reads as a list letter", "No\\. 5 is the largest"],
    ["an abbreviation before a hard break", "No\\.  \nfive"],
    ["a roman numeral", "iii\\) is the third case"],
    ["a year on a later line of a list item", "- intro\n  2030\\. soft"],
    ["a dash after a soft break", "intro\n\\- soft line"],
    ["an ordered marker after a soft break", "intro\n1\\. soft"],
    ["a heading marker after a hard break", "intro  \n\\# hard line"],
    ["a dash underline after a hard break", "intro  \n\\--"],
    ["an equals underline after a hard break", "intro  \n\\="],
    ["a marker before bold text", "\\- **5 GW** is the change"],
  ])("%s keeps its backslash", (_name, md) => {
    const first = reload(md)
    expect(first.markdown).toBe(md)
    expect(reload(first.markdown).json).toEqual(first.json)
  })

  it.each(["2030. x", "# x", "- x", "+ x", "---", "- - -", "-- -", "  - x"])(
    "typed %j reloads as one paragraph",
    (typed) => {
      const { markdown } = reload(doc(text(typed)))
      expect(reload(markdown).json).toEqual(doc(text(typed.trim())))
    },
  )

  it.each(["    - x", "\t# x", "    ---", "\n    - x"])(
    "typed %j at the document start, where the save trims the indent, stays text",
    (typed) => {
      const { markdown } = reload(doc(text(typed)))
      expect(reload(markdown).json).toEqual(doc(text(typed.trim())))
    },
  )

  it.each(["    - x", "\t# x", "    ---", "    ="])(
    "typed %j below text in a list item stays text",
    (typed) => {
      const paragraph = { type: "paragraph", content: [text(`in\n${typed}`)] }
      const list = { type: "bulletList", content: [{ type: "listItem", content: [paragraph] }] }
      const { markdown } = reload({ type: "doc", content: [list] })
      const reloaded: JSONContent = reload(markdown).json
      const item = reloaded.content?.[0].content?.[0]
      expect(item?.content?.map((n) => n.type)).toEqual(["paragraph"])
    },
  )

  it.each([" - x", "\t- x", " # x", " ---", " 1. x"])(
    "typed %j below text in a task item stays text",
    (typed) => {
      const paragraph = { type: "paragraph", content: [text(`in\n${typed}`)] }
      const list = { type: "taskList", content: [{ type: "taskItem", content: [paragraph] }] }
      const { markdown } = reload({ type: "doc", content: [list] })
      const reloaded: JSONContent = reload(markdown).json
      const item = reloaded.content?.[0].content?.[0]
      const indent = typed.startsWith("\t") ? "   " : " "
      const saved = { type: "paragraph", content: [text(`in\n${indent}${typed.trim()}`)] }
      expect(item?.content).toEqual([saved])
    },
  )

  it("an indented marker after one empty paragraph stays text", () => {
    const marker = { type: "paragraph", content: [text("    - x")] }
    const { markdown } = reload({ type: "doc", content: [{ type: "paragraph" }, marker] })
    expect(markdown).toBe("\\- x")
  })

  it("an indented marker in the middle of a document gets no backslash", () => {
    const paragraph = (t: string) => ({ type: "paragraph", content: [text(t)] })
    const { markdown } = reload({ type: "doc", content: [paragraph("a"), paragraph("    - x")] })
    expect(markdown).toBe("a\n\n    - x")
  })

  it("a dash before a trailing non-breaking space stays text", () => {
    const { markdown } = reload(doc(text("-\u00a0")))
    expect(reload(markdown).json).toEqual(doc(text("-")))
  })

  it("a marker after bold text that ends in a line break stays text", () => {
    const { markdown } = reload(doc(text("intro\n", "bold"), text("- x")))
    const { content } = reload(markdown).json
    expect(content?.map((n) => n.type)).toEqual(["paragraph"])
  })

  it("an ordered marker on the line after a leading hard break stays text", () => {
    const { markdown } = reload(doc({ type: "hardBreak" }, text("2030. x")))
    const { content } = reload(markdown).json
    expect(content?.map((n) => n.type)).toEqual(["paragraph"])
  })

  it.each([
    ["a tag and a negative number", "#tag and -5 GW"],
    ["a negative number", "-5 GW"],
    ["a decimal", "3.5 GW"],
    ["a longer word with a full stop", "Coal. It ends."],
    ["an abbreviation after a soft break", "intro\nNo. 5"],
    ["a bold year", "**2030.** bold"],
    ["dashes before bold text", "---**bold**"],
    ["a year in a heading", "## 2030. Outlook"],
    ["a year after a soft break", "intro\n2030. soft"],
    ["table cells", "| A   | B   |\n| --- | --- |\n| - 5 | # x |"],
    ["real lists", "- one\n- two\n\ntext\n\n1. one\n2. two"],
    ["a real rule", "Above.\n\n---\n\nBelow."],
  ])("%s gets no backslash", (_name, md) => {
    expect(roundtrip(md)).toBe(md)
  })
})

describe("a task item with several lines", () => {
  const text = (t: string): JSONContent => ({ type: "text", text: t })
  const paragraph = (...content: JSONContent[]): JSONContent => ({ type: "paragraph", content })
  const tasks = (...content: JSONContent[]): JSONContent => ({
    type: "taskList",
    content: [{ type: "taskItem", attrs: { checked: false }, content }],
  })
  const bold: JSONContent = { type: "text", marks: [{ type: "bold" }], text: "in\nhello" }
  const hardBreak = { type: "hardBreak" }

  it.each<[string, JSONContent, string]>([
    ["a soft break", tasks(paragraph(text("in\nhello"))), "- [ ] in\n  hello"],
    ["an indented line", tasks(paragraph(text("in\n hello"))), "- [ ] in\n   hello"],
    ["a hard break", tasks(paragraph(text("in"), hardBreak, text("hello"))), "- [ ] in  \n  hello"],
    ["bold over two lines", tasks(paragraph(bold)), "- [ ] **in\n  hello**"],
    [
      "a nested task",
      tasks(paragraph(text("a\nb")), tasks(paragraph(text("c\nd")))),
      "- [ ] a\n  b\n  - [ ] c\n    d",
    ],
    [
      "a second paragraph",
      tasks(paragraph(text("a\nb")), paragraph(text("c"))),
      "- [ ] a\n  b\n\n  c",
    ],
    [
      "a quote",
      { type: "blockquote", content: [tasks(paragraph(text("a\nb")))] },
      "> - [ ] a\n>   b",
    ],
  ])("%s keeps its lines in one paragraph", (_name, block, markdown) => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.commands.setContent({ type: "doc", content: [block, paragraph(text("end"))] })
    const before = editor.getJSON()
    const saved = editorMarkdown(editor)
    editor.commands.setContent(saved, { contentType: "markdown" })
    const after = editor.getJSON()
    editor.destroy()
    expect(saved).toBe(`${markdown}\n\nend`)
    expect(after).toEqual(before)
  })

  it("a deeply indented line does not become a code block", () => {
    const md = "- [ ] a\n     x"
    const editor = newReportEditor({ content: "", editable: true })
    editor.commands.setContent(tasks(paragraph(text("a\n      x"))))
    expect(editorMarkdown(editor)).toBe(md)
    editor.destroy()
    expect(roundtrip(md)).toBe(md)
  })

  it("a heading below the first line stays a heading", () => {
    const md = "- [ ] a\n  # h"
    expect(roundtrip(md)).toBe(md)
  })
})

describe("mixed documents", () => {
  it("round trips task lists, footnotes, tables, callouts and charts together byte-identical", () => {
    const md = [
      "# Report",
      "",
      "- [ ] todo",
      "  - [x] nested",
      "- [x] done",
      "",
      "A claim[^1] in prose.",
      "",
      "| a   | b   |",
      "| --- | --- |",
      "| 1   | 2   |",
      "",
      "> [!NOTE]",
      "> Remember this.",
      "",
      '::chart{source="statistics" form="bar"}',
      "",
      "[^1]: First line of the note",
      "    continued on a second line",
    ].join("\n")
    expect(roundtrip(md)).toBe(md)
  })

  it("keeps task items and footnotes when text elsewhere is edited", () => {
    const md = "Hello body\n\n- [ ] todo\n- [x] done\n\nTerm[^1]\n\n[^1]: Footnote text"
    const editor = newReportEditor({ content: md, editable: true })
    editor.commands.insertContentAt(1 + "Hello body".length, " EDITED")
    const out = editorMarkdown(editor)
    editor.destroy()
    expect(out).toBe(md.replace("Hello body", "Hello body EDITED"))
  })
})
