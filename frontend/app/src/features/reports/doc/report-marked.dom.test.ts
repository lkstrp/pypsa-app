import type { Editor, JSONContent } from "@tiptap/core"
import { afterEach, describe, expect, it } from "vitest"
import { fastestMs } from "@/test/fastest-ms"
import lock from "../../../../package-lock.json"
import { editorMarkdown, newReportEditor } from "./editor"
import { blockScope, capWhitespace, inlineScope, reportMarked } from "./report-marked"

const BOUND_MS = 1000
const editors: Editor[] = []

function open(content = ""): Editor {
  const editor = newReportEditor({ content, editable: true })
  editors.push(editor)
  return editor
}

afterEach(() => {
  for (const editor of editors.splice(0)) editor.destroy()
})

/** The blocks of `md` as `type[level]:text`. */
function blocks(md: string): string[] {
  const doc = open().markdown!.parse(md)
  return (doc.content ?? []).map((node) => `${node.type}${node.attrs?.level ?? ""}:${text(node)}`)
}

function text(node: JSONContent): string {
  return node.text ?? (node.content ?? []).map(text).join("")
}

/** The text runs of the first block, each with its mark names. */
function runs(md: string): [string | undefined, string[]][] {
  const doc = open().markdown!.parse(md)
  return (doc.content?.[0]?.content ?? []).map((node) => [
    node.text ?? node.type,
    (node.marks ?? []).map((mark) => mark.type).sort(),
  ])
}

describe("the marked instance", () => {
  it("is the one copy of marked that @tiptap/markdown parses with", () => {
    const packages: Record<string, { version?: string }> = lock.packages
    expect(packages["node_modules/@tiptap/markdown/node_modules/marked"]).toBeUndefined()
    expect(packages["node_modules/marked"]?.version).toBe("17.0.6")
  })

  it("does not gather the tokenizers of earlier editors", () => {
    const tokenizers = (editor: Editor) => {
      const { extensions } = editor.markdown!.instance.defaults
      return [extensions?.block?.length, extensions?.inline?.length]
    }
    const first = tokenizers(open())
    for (let i = 0; i < 19; i++) open()
    expect(tokenizers(open())).toEqual(first)
  })

  it("scopes each lex call to its own source and restores the outer one", () => {
    const marked = reportMarked()
    const seen: unknown[] = []
    marked.use({
      extensions: [
        {
          name: "probe",
          level: "block",
          tokenizer(src) {
            if (!src.startsWith("> ")) seen.push(blockScope()?.source)
            return undefined
          },
        },
        {
          name: "inlineProbe",
          level: "inline",
          tokenizer() {
            const { missed } = inlineScope()
            seen.push(missed.size)
            missed.add("?")
            return undefined
          },
        },
      ],
    })

    new marked.Lexer(marked.defaults).lex("> a\n\nb")

    // The quoted source, then the outer one for the blank lines and for `b`.
    expect(seen).toEqual(["a", "> a\n\nb", "> a\n\nb", 0, 0])
    expect(blockScope()).toBeUndefined()
  })
})

describe("setext headings", () => {
  it.each([
    ["one\ntwo\nthree\n===", ["heading1:one\ntwo\nthree"]],
    ["one\ntwo\n---\nthree", ["heading2:one\ntwo", "paragraph:three"]],
    ["- item\n\ntitle\n===", ["bulletList:item", "heading1:title"]],
    ["> quote\n\ntitle\n===", ["blockquote:quote", "heading1:title"]],
    ["```\ncode\n```\ntitle\n===", ["codeBlock:code", "heading1:title"]],
    ["one\n\ntwo\n===", ["paragraph:one", "heading1:two"]],
    ["one\n> two\n===", ["paragraph:one", "blockquote:two\n==="]],
    ["one\ntwo\n\nthree\nfour\n===", ["paragraph:one\ntwo", "heading1:three\nfour"]],
    ["a\n***\nb\n===", ["heading1:a\n***\nb"]],
  ])("parses %j", (md, expected) => {
    expect(blocks(md)).toEqual(expected)
  })
})

describe("link definitions", () => {
  it("takes none from a paragraph line above a delimiter row", () => {
    const md = "a\n[x]: http://wrong.example\n|---|\n\nsee [x]\n\n[x]: http://right.example"
    expect(editorMarkdown(open(md))).toContain("see [x](http://right.example)")
  })
})

describe("emphasis around code spans and tags", () => {
  it.each([
    [
      "**a `**` b**",
      [
        ["a ", ["bold"]],
        ["**", ["bold", "code"]],
        [" b", ["bold"]],
      ],
    ],
    [
      "*a `b*` c*",
      [
        ["a ", ["italic"]],
        ["b*", ["code", "italic"]],
        [" c", ["italic"]],
      ],
    ],
    // A marked span holding a tag stays verbatim, which needs its closing stars found.
    ["**a <br x='**'> b**", [["opaqueInline", []]]],
    [
      "*a `x``*` b*",
      [
        ["a `x``", ["italic"]],
        ["` b*", []],
      ],
    ],
  ])("parses %j", (md, expected) => {
    expect(runs(md)).toEqual(expected)
  })

  it("keeps a link holding stars inside bold text", () => {
    const md = "**a [b](c**) `d**` e**"
    const out = editorMarkdown(open(md))
    expect(runs(out)).toEqual(runs(md))
    expect(runs(md)[0]).toEqual(["a ", ["bold"]])
  })
})

describe("parse cost", () => {
  const newlines = "\n".repeat(200_000)

  it.each([
    ["a code block holding newlines", `\`\`\`\na${newlines}b\n\`\`\``],
    ["a code block in a callout", `> [!NOTE]\n> \`\`\`\n> a${"\n> ".repeat(70_000)}b\n> \`\`\``],
  ])(
    "parses %s under the bound",
    (_, src) => {
      const editor = open()
      expect(fastestMs(() => editor.markdown!.parse(src))).toBeLessThan(BOUND_MS)
    },
    60_000,
  )
})

describe("capWhitespace", () => {
  it("cuts an inner run to 1,000 characters and leaves a trailing one", () => {
    const run = "\n".repeat(1_200)
    expect(capWhitespace(`a${run}b${run}`)).toBe(`a${"\n".repeat(1_000)}b${run}`)
  })
})
