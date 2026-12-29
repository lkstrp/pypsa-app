import type { JSONContent } from "@tiptap/core"
import { DOMSerializer } from "@tiptap/pm/model"
import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"
import { inlineKind, OPAQUE_INLINE_NAME, opaqueInlineTokenizer } from "./opaque-inline"

function roundtrip(md: string): string {
  const editor = newReportEditor({ content: md, editable: true })
  const out = editorMarkdown(editor)
  editor.destroy()
  return out
}

function countInline(md: string): number {
  const editor = newReportEditor({ content: md, editable: true })
  const n = JSON.stringify(editor.getJSON()).split(`"type":"${OPAQUE_INLINE_NAME}"`).length - 1
  editor.destroy()
  return n
}

// Alone on a line these are HTML blocks, which `OpaqueBlock` keeps.
const BLOCK_HTML = ["<br/>", "<span>", "</span>"]

const CLAIMED: [string, string][] = [
  ["inline display math", "$$x_i^2$$"],
  ["a kbd element", "Press <kbd>Ctrl</kbd> + C"],
  ["a br tag", "x<br>y"],
  ["a span with a style", '<span style="color:red">t</span>'],
  ["a sup element", "2<sup>n</sup>"],
  ["nested elements", "<b><i>x</i></b>"],
  ["an open tag closed on the next line", "<span>a\nb</span>"],
  ["an inline comment", "a <!-- c --> b"],
]

describe("opaque inline", () => {
  it.each(CLAIMED)("round trips %s byte-identical", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
    expect(countInline(md)).toBeGreaterThan(0)
  })

  const long = "x".repeat(3_000)
  it.each([
    ["an inline comment", `a <!-- ${long} --> b`],
    ["a data: image tag", `a <img src="data:image/png;base64,${long}"> b`],
    ["a tag with a title", `a <span title="${long}">t</span> b`],
    ["inline display math", `a $$${long}$$ b`],
  ])("saves %s of 3,000 characters back unchanged", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
  })

  it("claims long display math whole, so the dollars after it do not pair up", () => {
    const md = `a $$${long}$$e$ f`
    expect(countInline(md)).toBe(1)
    expect(roundtrip(md)).toBe(md)
  })

  it("keeps a long comment that follows unclosed tags", () => {
    const comment = `<!-- ${long} -->`
    expect(roundtrip(`${"a <b c ".repeat(40)}${comment} d`)).toContain(`${comment} d`)
  })

  it.each([
    ["inequalities", "a<b, "],
    ["unclosed instructions", "a <? "],
  ])("keeps a data: image that follows 64 %s", (_label, text) => {
    const image = `<img src="data:image/png;base64,${long}">`
    expect(roundtrip(`${text.repeat(64)}${image} d`)).toContain(`${image} d`)
  })

  it.each(["a<b, ", "a <? "])("keeps an element holding many %j whole", (text) => {
    const md = `see <u>${text.repeat(20)}c</u> end`
    expect(countInline(md)).toBe(1)
    expect(roundtrip(md)).toBe(md)
  })

  it.each(BLOCK_HTML)("round trips %s on its own line byte-identical", (md) => {
    expect(roundtrip(md)).toBe(md)
  })

  it.each([
    ["an unmatched open tag", "a <span> b"],
    ["a stray close tag", "a </span> b"],
    ["a self-closing br", "a <br/> b"],
  ])("claims %s inline", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
    expect(countInline(md)).toBe(1)
  })

  it.each([
    ["prices", "$5 and $10"],
    ["a price range", "between $5-$10"],
    ["a code span", "`$a_b$`"],
    ["an escaped dollar", "\\$x$"],
  ])("round trips %s byte-identical without claiming it", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
    expect(countInline(md)).toBe(0)
  })

  it.each([
    ["bold", "**$x$**"],
    ["bold with underscores", "a __b $x$__ c"],
    ["italic", "*it <kbd>K</kbd> x*"],
    ["strike", "A ~~strike $x$~~ here."],
    ["a link", "See [the $x$ value](https://e.com)."],
    ["nested marks", "**a *$x$* b**"],
  ])("keeps %s around a claimed span byte-identical", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
  })

  it("keeps a mark with no claimed span as a mark", () => {
    expect(countInline("**bold** and [link](https://e.com)")).toBe(0)
  })

  it.each([
    ["bold", "**Costs \\$5M**", "bold"],
    ["a link", "[price \\$40/MWh](https://e.com)", "link"],
    ["italic", "*\\$x$ is not math*", "italic"],
  ])("keeps %s around an escaped dollar as a mark", (_label, md, mark) => {
    const editor = newReportEditor({ content: md, editable: true })
    const json = JSON.stringify(editor.getJSON())
    editor.destroy()
    expect(json).toContain(`"type":"${mark}"`)
    expect(countInline(md)).toBe(0)
  })

  it("claims a matched element as one node", () => {
    expect(countInline("<kbd>Ctrl</kbd>")).toBe(1)
    expect(countInline("<b><i>x</i></b>")).toBe(1)
    expect(countInline("<span>a\nb</span>")).toBe(2)
  })

  it("leaves autolinks to marked", () => {
    expect(countInline("<https://example.com>")).toBe(0)
    expect(countInline("<a@b.c>")).toBe(0)
  })

  it.each(["<kbd>x</kbd>", '<span style="color:red">x</span>', "<script>x</script>"])(
    "never puts %s into the editor DOM",
    (md) => {
      const editor = newReportEditor({ content: `a ${md} b`, editable: true })
      const dom = editor.view.dom
      expect(dom.querySelector("kbd, span[style], script")).toBeNull()
      editor.destroy()
    },
  )

  it.each(["Press <kbd>K</kbd> now.", "Costs \\$x$."])(
    "keeps the source of %s through copy and paste",
    (md) => {
      const editor = newReportEditor({ content: md, editable: true })
      const { doc } = editor.state
      const slice = doc.slice(1, doc.content.size - 1)
      const div = document.createElement("div")
      div.appendChild(DOMSerializer.fromSchema(editor.schema).serializeFragment(slice.content))
      editor.commands.clearContent()
      editor.view.pasteHTML(div.innerHTML)
      expect(editorMarkdown(editor)).toBe(md)
      editor.destroy()
    },
  )

  it.each(["Press <kbd>K</kbd> now."])("copies the source of %s as plain text", (md) => {
    const editor = newReportEditor({ content: md, editable: true })
    expect(editor.getText()).toBe(md)
    const div = document.createElement("div")
    div.appendChild(
      DOMSerializer.fromSchema(editor.schema).serializeFragment(editor.state.doc.content),
    )
    expect(div.textContent).toBe(md)
    editor.destroy()
  })
})

describe("dollar in typed text", () => {
  function saveText(text: string): string {
    const editor = newReportEditor({ content: "", editable: true })
    editor.commands.setContent({
      type: "doc",
      content: [{ type: "paragraph", content: [{ type: "text", text }] }],
    })
    const md = editorMarkdown(editor)
    editor.destroy()
    return md
  }

  function reloadText(md: string): string {
    const editor = newReportEditor({ content: md, editable: true })
    const text = editor.state.doc.textContent
    editor.destroy()
    expect(countInline(md)).toBe(0)
    return text
  }

  it.each(["see $x_i*y$ here", "$a$b$", "$$x$$", "a \\$x$ b", "$5 and $10", "$a $b$"])(
    "reloads %s as the same text",
    (text) => {
      expect(reloadText(saveText(text))).toBe(text)
    },
  )

  it("leaves a dollar that opens no math unescaped", () => {
    expect(saveText("$5 and $10")).toBe("$5 and $10")
  })

  it("keeps private-use characters the text already holds", () => {
    const text = "a \uE000 \uE001 $x$ b"
    expect(saveText(text)).toBe("a \uE000 \uE001 \\$x$ b")
  })

  it("saves a long line of dollars and equals in bounded time", () => {
    const start = performance.now()
    saveText("$a ==b ".repeat(6000))
    // Copying the rest of the line per delimiter, this took several seconds.
    expect(performance.now() - start).toBeLessThan(1000)
  })
})

describe("a mark applied across a chip", () => {
  it.each([
    ["highlight", "a <kbd>K</kbd> b"],
    ["bold", "a <kbd>K</kbd> b"],
    ["italic", "a <kbd>K</kbd> b"],
    ["strike", "a <kbd>K</kbd> b"],
    ["bold", "a<kbd>K</kbd>b"],
  ])("saves %s over %s so it reads back as the mark", (mark, md) => {
    const editor = newReportEditor({ content: md, editable: true })
    editor.commands.selectAll()
    editor.commands.setMark(mark)
    const saved = editorMarkdown(editor)
    editor.destroy()

    const reloaded = newReportEditor({ content: saved, editable: true })
    const nodes = (reloaded.getJSON().content?.[0].content ?? []) as JSONContent[]
    reloaded.destroy()
    const words = nodes.filter((n) => n.type !== "text" || n.text?.trim())
    expect(words.map((n) => n.type)).toEqual(["text", OPAQUE_INLINE_NAME, "text"])
    for (const n of words.filter((n) => n.type === "text")) {
      expect(n.marks?.map((m) => m.type)).toEqual([mark])
    }
    expect(roundtrip(saved)).toBe(saved)
  })

  it("writes the mark around the words on each side of the chip", () => {
    const editor = newReportEditor({ content: "a <kbd>K</kbd> b", editable: true })
    editor.commands.selectAll()
    editor.commands.setMark("highlight")
    expect(editorMarkdown(editor)).toBe("==a== <kbd>K</kbd> ==b==")
    editor.destroy()
  })
})

describe("inline HTML cost", () => {
  it("claims each tag of a long line of unclosed tags in bounded time", () => {
    let src = "<b>x".repeat(10000)
    const start = performance.now()
    while (src) {
      const token = opaqueInlineTokenizer.tokenize(src, [], {} as never)
      src = src.slice(token?.raw?.length || 1)
    }
    // Unbounded, this scan took about 5 s.
    expect(performance.now() - start).toBeLessThan(1000)
  })

  it("tokenizes a long line of unclosed == in bounded time", () => {
    let src = "==a ".repeat(32000)
    const start = performance.now()
    while (src) {
      const token = opaqueInlineTokenizer.tokenize(src, [], {} as never)
      src = src.slice(token?.raw?.length || 1)
    }
    expect(performance.now() - start).toBeLessThan(1000)
  })

  it("parses deeply nested marks in bounded time", () => {
    let md = "x"
    for (let i = 0; i < 22; i++) md = i % 2 ? `**a ${md} b**` : `~~a ${md} b~~`
    const start = performance.now()
    expect(countInline(md)).toBe(0)
    // Parsing each mark's children twice, this was 2^22 parses.
    expect(performance.now() - start).toBeLessThan(1000)
  })

  it.each([
    ["a line of unclosed tags", "<b>x".repeat(200)],
    ["an element longer than the scan", `<span>${"x".repeat(3000)}</span>`],
  ])("round trips %s byte-identical", (_label, md) => {
    expect(roundtrip(md)).toBe(md)
  })
})

describe("inline kind", () => {
  it.each([
    ["$x_i$", undefined],
    ["$$x$$", "doubleDollar"],
    ["<kbd>Ctrl</kbd>", "html"],
    ["==a == b==", "equals"],
    ["[^note]", "footnoteRef"],
    ["**Term[^1]**", undefined],
    ["==$x$==", undefined],
  ])("%s is %s", (raw, kind) => {
    expect(inlineKind(raw)).toBe(kind)
  })
})
