import type { Editor, JSONContent } from "@tiptap/core"
import { afterEach, describe, expect, it, vi } from "vitest"
import { expectLinearCost } from "@/test/fastest-ms"
import { newReportEditor, setReportMarkdown } from "./editor"
import { INLINE_WINDOW } from "./tokenizer-start"

const BOUND_MS = 1000
const editors: Editor[] = []

function open(): Editor {
  const editor = newReportEditor({ content: "", editable: true })
  editors.push(editor)
  return editor
}

afterEach(() => {
  for (const editor of editors.splice(0)) editor.destroy()
})

const fillTo = (length: number, src: string) => src.repeat(Math.ceil(length / src.length))
/** The characters a cost case repeats its source up to. */
const SIZE = 200_000

describe("parse cost", () => {
  it.each<[string, (size: number) => string]>([
    ["a chart holding one long word", (size) => `::chart{${fillTo(size, "a")}}`],
    ["indented charts", (size) => fillTo(size, "  ::chart{a=b}\n")],
    [":::a lines", (size) => fillTo(size, ":::a\n")],
    ["comments with text after them", (size) => fillTo(size, "<!---->x\n")],
    ["a container of newlines", (size) => `:::x${fillTo(size, "\n")}:::`],
    ["a note container of newlines", (size) => `:::note${fillTo(size, "\n")}:::`],
    ["code spans in one paragraph", (size) => fillTo(size, "`a` ")],
    ["bold words in one paragraph", (size) => fillTo(size, "**a** ")],
    ["one-letter paragraphs", (size) => fillTo(size, "a\n\n")],
    ["one-letter quoted paragraphs", (size) => fillTo(size, "> a\n\n")],
    ["a / # b lines", (size) => fillTo(size, "a\n# b\n")],
    [":::a lines with blank lines", (size) => fillTo(size, ":::a\n\n")],
    ["indented lines under a list item", (size) => `- a\n${fillTo(size, "  b\n")}`],
    ["a / *** lines", (size) => fillTo(size, "a\n***\n")],
    ["callouts", (size) => fillTo(size, "> [!NOTE]\n> a\n\n")],
    ["closed rows", (size) => fillTo(size, ":::row\na\n:::\n")],
    [
      "comments holding fences between :::a lines",
      (size) => fillTo(size, ":::a\n<!--\n```\n-->\n"),
    ],
    ["pseudo tables", (size) => fillTo(size, "x\n|a|\n|-|\n    b\n")],
    ["mismatched pseudo tables", (size) => fillTo(size, "x\n|a|\n|-|-|\n    b\n")],
    ["ordered lists between headings", (size) => fillTo(size, "1. a\n\n## b\n\n")],
    ["task lists between headings", (size) => fillTo(size, "- [ ] a\n\n## b\n\n")],
    ["task items with blank lines between them", (size) => fillTo(size, "- [ ] a\n\n")],
    ["a task item followed by blank lines", (size) => `- [ ] a\n${fillTo(size, "\n")}b`],
    ["a list item holding backticks", (size) => `1. a\n   ${fillTo(size, "`")}x\``],
    ["underlined words in one paragraph", (size) => fillTo(size, "++a++ ")],
    ["header lines a cell short of their table", (size) => fillTo(size, "a|b\n|-|\n")],
    ["delimiter rows a cell apart", (size) => fillTo(size, "|-|\n|-|-|\n")],
    ["definitions that pass for table headers", (size) => fillTo(size, "[a]: `|`\n|-|\n")],
    ["unclosed footnote references", (size) => fillTo(size, "[^")],
    ["unclosed elements", (size) => fillTo(size, "<b>x")],
    ["unclosed processing instructions", (size) => `a ${fillTo(size, "<?")}`],
    ["unclosed inline comments", (size) => `a ${fillTo(size, "<!--")}`],
    ["unclosed declarations", (size) => `a ${fillTo(size, "<!a ")}`],
    ["tags with overlapping quotes", (size) => fillTo(size, `a <b c="x" d='y" e="`)],
    ["dollars that open no math", (size) => fillTo(size, "$a ")],
    ["double dollars that open no math", (size) => fillTo(size, "$$a ")],
    ["unclosed references", (size) => fillTo(size, ":run{")],
    ["unclosed quoted references", (size) => fillTo(size, ':run{"')],
    ["unclosed references with an escaped quote", (size) => fillTo(size, ':run{\\"')],
    ["non-breaking space paragraphs", (size) => fillTo(size, "\u00a0\n\n")],
    ["lines of a lone <", (size) => fillTo(size, "<\n")],
    ["lines of an unclosed tag", (size) => fillTo(size, "<x\n")],
    ["lines of text after double dollars", (size) => fillTo(size, "$$x\n")],
    [
      "a task item holding spaces before a line separator",
      (size) => `- [ ] ${fillTo(size, " ")}x\u2028y`,
    ],
    ["words joined by ++", (size) => fillTo(size, "a++")],
    ["words joined by ++ before a lone @", (size) => `${fillTo(size, "a++")}@`],
    ["elements holding unclosed instructions", (size) => fillTo(size, "<b><?")],
    ["elements holding unclosed comments", (size) => fillTo(size, "<b><!--")],
    ["indented unclosed elements", (size) => fillTo(size, " <div>\n\n")],
    ["indented line breaks", (size) => fillTo(size, "   <br>\n\n")],
    ["instructions a space apart in a quote", (size) => fillTo(size, "> <?")],
    [
      "nested list items above a delimiter row",
      (size) => fillTo(size, `${"- ".repeat(100)}a\n|-|\n\n`),
    ],
  ])(
    "parses %s under the bound",
    (_, source) => {
      const editor = open()
      const parse = (size: number) => {
        const src = source(size)
        return () => void editor.markdown!.parse(src)
      }
      expectLinearCost(parse, SIZE, BOUND_MS)
    },
    60_000,
  )
})

/** The inline nodes of every block, as `type` or the text with its mark names. */
function inline(md: string): string[] {
  const walk = (node: JSONContent): string[] => {
    if (node.type === "text") {
      return [[node.text, ...(node.marks ?? []).map((mark) => mark.type)].join("|")]
    }
    return node.content ? node.content.flatMap(walk) : [node.type!]
  }
  return walk(open().markdown!.parse(md))
}

const types = (md: string) => (open().markdown!.parse(md).content ?? []).map((node) => node.type)

describe("nested markers on one line", () => {
  // Nesting this deep overflows the stack, which the editor answers by opening the source.
  it.each<[string, (size: number) => string]>([
    ["numbered", (size) => fillTo(size, "1. ")],
    ["lettered", (size) => fillTo(size, "a. ")],
  ])(
    "opens %s markers under the bound",
    (_, source) => {
      const editor = open()
      vi.spyOn(console, "warn").mockImplementation(() => {})
      const parse = (size: number) => {
        const src = `${source(size)}x`
        return () => setReportMarkdown(editor, src, { emitUpdate: false })
      }
      expectLinearCost(parse, SIZE, BOUND_MS)
    },
    60_000,
  )
})

describe("long blocks", () => {
  it("parses a long container", () => {
    const { content } = open().markdown!.parse(`:::row\n${"a\n\n".repeat(500)}:::`)
    expect(content?.map((node) => node.type)).toEqual(["rowContainer"])
    expect(content![0].content).toHaveLength(500)
  })

  it("parses a row in a row in a callout", () => {
    const { content } = open().markdown!.parse(
      "> [!TIP]\n> :::row\n> :::row\n> a\n> :::\n> b\n> :::\nc",
    )
    const shape = (node: JSONContent): unknown =>
      node.text ?? [node.type, ...(node.content ?? []).map(shape)]
    expect(content?.map(shape)).toEqual([
      ["calloutNode", ["rowContainer", ["rowContainer", ["paragraph", "a"]], ["paragraph", "b"]]],
      ["paragraph", "c"],
    ])
  })
})

describe("a directive indented by two spaces", () => {
  it.each([
    ["::chart{kind=bar}", "chartDirective"],
    [":::row\nb\n:::", "rowContainer"],
  ])("still parses %j", (directive, type) => {
    expect(types(`  ${directive}\nc`)).toEqual(["paragraph", type, "paragraph"])
    expect(types(`# a\n  ${directive}`)).toEqual(["heading", "paragraph", type])
  })

  it.each(["::table{address=table:a}", "::other{a=b}"])("keeps %j as text", (directive) => {
    expect(types(`  ${directive}\nc`)).toEqual(["paragraph"])
  })

  it("stays text after any other character", () => {
    expect(types("a ::chart{kind=bar}")).toEqual(["paragraph"])
    // Both hand the hook the same text, so a remembered answer would be wrong here.
    expect(types("  ::chart{kind=bar}")).toEqual(["paragraph", "chartDirective"])
  })

  it("stays text when the container never closes", () => {
    expect(types("  :::row\nb")).toEqual(["paragraph"])
  })
})

describe("an opener far from the start", () => {
  it.each([
    ["::chart{kind=bar}", "chartDirective"],
    ["::table{address=table:a}", "tableDirective"],
    ["> [!NOTE]\n> b", "calloutNode"],
    [":::row\nb\n:::", "rowContainer"],
    ["$$\nb\n$$", "blockMath"],
    ["<!-- b -->", "opaqueBlock"],
    ["  <div>", "opaqueBlock"],
    ["[^1]: b", "opaqueBlock"],
  ])("still ends a long paragraph at %j", (opener, type) => {
    expect(types(`${"a\n".repeat(2_000)}${opener}`)).toEqual(["paragraph", type])
  })

  it("stops at a delimiter row that makes no table", () => {
    expect(types("a\nb\n|-|-|\n<br>")).toEqual(["paragraph", "paragraph", "opaqueBlock"])
  })

  // Text of `length` characters, ending in a space.
  const words = (length: number) => "ab ".repeat(length).slice(-length)

  it.each([
    ["just past the window", INLINE_WINDOW + 40],
    ["across the window edge", INLINE_WINDOW - 2],
    ["far past the window", 5 * INLINE_WINDOW],
  ])("parses inline syntax %s", (_, at) => {
    const before = words(at)
    expect(inline(`${before}:run{id="r"} b`)).toEqual([before, "entityRef", " b"])
    expect(inline(`${before}==c== b`)).toEqual([before, "c|highlight", " b"])
    expect(inline(`${before}$x$ b`)).toEqual([before, "inlineMath", " b"])
    expect(inline(`${before}++u++ b`)).toEqual([before, "u|underline", " b"])
  })

  it.each(["someone@example.com", "https://example.com/a/b", "www.example.com"])(
    "keeps %s across the window edge one link",
    (address) => {
      for (const at of [INLINE_WINDOW - 12, INLINE_WINDOW - 4, INLINE_WINDOW]) {
        const before = words(at)
        expect(inline(`${before}${address} b`)).toEqual([before, `${address}|link`, " b"])
      }
    },
  )

  // Unspaced text has nowhere to cut but the window end.
  it.each(["someone@example.com", "https://example.com/a", "www.example.com"])(
    "keeps %s after unspaced text one link",
    (address) => {
      for (const at of [INLINE_WINDOW - 2, INLINE_WINDOW - 1, INLINE_WINDOW]) {
        const before = "文".repeat(at)
        expect(inline(`${before}${address}`)).toEqual([before, `${address}|link`])
      }
    },
  )
})
