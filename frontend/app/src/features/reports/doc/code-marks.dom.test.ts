import { describe, expect, it } from "vitest"
import { editorMarkdown, newReportEditor } from "./editor"

/** The markdown after `mark` is set on `from` to `to` of a report, and after it is loaded again. */
function markRange(md: string, mark: string, from: number, to: number): string[] {
  const editor = newReportEditor({ content: md, editable: true })
  editor.commands.setTextSelection({ from, to })
  editor.commands.setMark(mark, mark === "link" ? { href: "https://e.com" } : {})
  const saved = editorMarkdown(editor)
  editor.destroy()
  const again = newReportEditor({ content: saved, editable: true })
  const reloaded = editorMarkdown(again)
  again.destroy()
  return [saved, reloaded]
}

describe("marks on inline code", () => {
  it.each([
    ["bold", "**`abcd`**", "`a`**`bc`**`d`"],
    ["italic", "*`abcd`*", "`a`*`bc`*`d`"],
    ["strike", "~~`abcd`~~", "`a`~~`bc`~~`d`"],
    ["underline", "++`abcd`++", "`a`++`bc`++`d`"],
    ["highlight", "==`abcd`==", "`a`==`bc`==`d`"],
    ["link", "[`abcd`](https://e.com)", "`a`[`bc`](https://e.com)`d`"],
  ])("writes %s around the backticks, never inside", (mark, whole, part) => {
    expect(markRange("`abcd`", mark, 1, 5)).toEqual([whole, whole])
    expect(markRange("`abcd`", mark, 2, 4)).toEqual([part, part])
  })

  it.each(["bold", "italic", "strike"])("drops %s from code inside a word", (mark) => {
    expect(markRange("`Bus`es", mark, 1, 4)).toEqual(["`Bus`es", "`Bus`es"])
    expect(markRange("mini`Bus`", mark, 5, 8)).toEqual(["mini`Bus`", "mini`Bus`"])
  })

  it("keeps bold that covers the whole word around the code", () => {
    expect(markRange("mini`Bus`es", "bold", 1, 10)).toEqual(["**mini`Bus`es**", "**mini`Bus`es**"])
  })

  it.each([
    "see [**`run.py`**](https://e.com)s",
    "看[*`run.py`*](https://e.com)文件",
    "mini[~~`Bus`~~](https://e.com)es",
    "[mini](https://e.com)**`Bus`**",
  ])("saves %s unchanged, as a link bracket stands before the word", (md) => {
    expect(markRange(md, "bold", 1, 1)).toEqual([md, md])
  })

  it.each([
    "**`a`**==b== c",
    "**`a`**++b++ c",
    "~~`a`~~**b** c",
    "c ==b==**`a`**",
    "c ++b++**`a`**",
    "c ~~b~~**`a`**",
  ])("saves %s unchanged, as the word's own delimiter stands before it", (md) => {
    expect(markRange(md, "bold", 1, 1)).toEqual([md, md])
  })

  it("drops bold from code before a struck word, where it would read back as text", () => {
    expect(markRange("`a`~~b~~ c", "bold", 1, 2)).toEqual(["`a`~~b~~ c", "`a`~~b~~ c"])
  })

  it.each([
    ["inside the link", "[`Bus`es](https://e.com)", 1, 4, "[`Bus`es](https://e.com)"],
    [
      "that runs on past the link",
      "`a`[`b`](https://e.com)s",
      1,
      3,
      "**`a`**[`b`](https://e.com)s",
    ],
  ])("drops bold next to a word %s", (_name, md, from, to, saved) => {
    expect(markRange(md, "bold", from, to)).toEqual([saved, saved])
  })
})

/** The markdown after `text` is typed into an empty report, one key at a time. */
function typed(text: string): string {
  const editor = newReportEditor({ content: "", editable: true })
  for (const char of text) {
    const { from, to } = editor.state.selection
    const insert = () => editor.state.tr.insertText(char, from, to)
    const handled = editor.view.someProp("handleTextInput", (f) =>
      f(editor.view, from, to, char, insert),
    )
    if (!handled) editor.view.dispatch(insert())
  }
  const saved = editorMarkdown(editor)
  editor.destroy()
  return saved
}

describe("typing after inline code", () => {
  it.each([
    ["`*.nc` and *.csv", "`*.nc` and \\*.csv"],
    ["`**kw` and **b", "`**kw` and \\*\\*b"],
    ["`_a` or b_ x", "`_a` or b\\_ x"],
    ["`~~a` or b~~ x", "`~~a` or b\\~\\~ x"],
    ["`==a` or b== x", "`==a` or b== x"],
    ["`*.nc` and *b* x", "`*.nc` and *b* x"],
  ])("keeps the code in %s", (text, saved) => {
    expect(typed(text)).toBe(saved)
  })
})
