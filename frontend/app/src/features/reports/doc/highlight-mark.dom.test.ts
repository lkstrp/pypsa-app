import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"
import { OPAQUE_INLINE_NAME } from "./opaque-inline"

function roundtrip(md: string): string {
  const editor = newReportEditor({ content: md, editable: true })
  const out = editorMarkdown(editor)
  editor.destroy()
  return out
}

function json(md: string): string {
  const editor = newReportEditor({ content: md, editable: true })
  const out = JSON.stringify(editor.getJSON())
  editor.destroy()
  return out
}

describe("highlight mark", () => {
  it("parses ==text== to a highlight mark and saves it unchanged", () => {
    expect(json("==text==")).toContain('"type":"highlight"')
    expect(roundtrip("==text==")).toBe("==text==")
  })

  it("keeps a single-character highlight", () => {
    expect(json("==a==")).toContain('"type":"highlight"')
    expect(roundtrip("==a==")).toBe("==a==")
  })

  it.each(["==a=b==", "==a = b=="])("parses %s, holding a single =, as a highlight", (md) => {
    expect(json(md)).toContain('"type":"highlight"')
    expect(json(md)).not.toContain(OPAQUE_INLINE_NAME)
    expect(roundtrip(md)).toBe(md)
  })

  it("reloads a highlight the editor applied to text holding = as a highlight", () => {
    const editor = newReportEditor({ content: "set a = b now", editable: true })
    editor.commands.setTextSelection({ from: 5, to: 10 })
    editor.commands.toggleHighlight()
    const md = editorMarkdown(editor)
    editor.destroy()
    expect(md).toBe("set ==a = b== now")
    expect(json(md)).toContain('"type":"highlight"')
  })

  it("keeps ==a == b== as one opaque inline", () => {
    const out = json("==a == b==")
    expect(out.split(`"type":"${OPAQUE_INLINE_NAME}"`).length - 1).toBe(1)
    expect(out).not.toContain('"type":"highlight"')
    expect(roundtrip("==a == b==")).toBe("==a == b==")
  })

  it("leaves a == b == c as plain text", () => {
    expect(json("a == b == c")).not.toContain("highlight")
    expect(json("a == b == c")).not.toContain(OPAQUE_INLINE_NAME)
    expect(roundtrip("a == b == c")).toBe("a == b == c")
  })

  it("leaves a === b === c as plain text", () => {
    expect(json("a === b === c")).not.toContain(OPAQUE_INLINE_NAME)
    expect(roundtrip("a === b === c")).toBe("a === b === c")
  })

  it("keeps a highlight around a math chip verbatim", () => {
    // The serializer would otherwise write `==a ==$x_i$== b==`, which is not stable.
    for (const md of ["==$x_i$==", "==a $x_i$ b=="]) {
      const out = json(md)
      expect(out).toContain(`"type":"${OPAQUE_INLINE_NAME}"`)
      expect(roundtrip(md)).toBe(md)
    }
  })

  it("saves markdown-special content in standard form and is stable after", () => {
    const once = roundtrip("==x_i==")
    expect(once).toBe("==x\\_i==")
    expect(roundtrip(once)).toBe(once)
  })
})

describe("== in typed text", () => {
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

  it.each(["see ==note==", "if a==b==c", "==a == b==", "===a==", "==a==b=="])(
    "reloads %s as the same plain text",
    (text) => {
      const md = saveText(text)
      const editor = newReportEditor({ content: md, editable: true })
      const out = JSON.stringify(editor.getJSON())
      const reloaded = editor.state.doc.textContent
      editor.destroy()
      expect(out).not.toContain('"type":"highlight"')
      expect(out).not.toContain(OPAQUE_INLINE_NAME)
      expect(reloaded).toBe(text)
      expect(roundtrip(md)).toBe(md)
    },
  )

  it("escapes only the = that opens a highlight", () => {
    expect(saveText("see ==note==")).toBe("see \\==note==")
  })

  it("leaves == that opens nothing unescaped", () => {
    expect(saveText("a == b == c")).toBe("a == b == c")
  })
})

describe("== inside a highlight the editor applied", () => {
  it.each(["a==b", "a = b", "=a=", "x===y"])("reloads a highlight over %s whole", (text) => {
    const editor = newReportEditor({ content: "", editable: true })
    editor.commands.setContent({
      type: "doc",
      content: [
        { type: "paragraph", content: [{ type: "text", text, marks: [{ type: "highlight" }] }] },
      ],
    })
    const md = editorMarkdown(editor)
    editor.destroy()
    const reloaded = newReportEditor({ content: md, editable: true })
    const nodes = reloaded.getJSON().content?.[0].content ?? []
    reloaded.destroy()
    expect(nodes).toEqual([{ type: "text", text, marks: [{ type: "highlight" }] }])
    expect(roundtrip(md)).toBe(md)
  })
})
