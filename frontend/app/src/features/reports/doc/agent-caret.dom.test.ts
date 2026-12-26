import type { Editor } from "@tiptap/core"
import type { Node as PMNode } from "@tiptap/pm/model"
import { undoDepth } from "@tiptap/pm/history"
import { Plugin, PluginKey } from "@tiptap/pm/state"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { endReplay, replayPlan, startReplay, type Replay } from "./agent-caret"
import { editorMarkdown, newReportEditor } from "./editor"

const editors: Editor[] = []
function editorOf(md: string): Editor {
  const editor = newReportEditor({ content: md, editable: true })
  editors.push(editor)
  return editor
}
/** Both documents come from one editor, so they share a schema and `Node.eq` can match units. */
function docsOf(before: string, after: string): { editor: Editor; before: PMNode; after: PMNode } {
  const editor = editorOf("")
  editor.commands.setContent(before, { contentType: "markdown" })
  const beforeDoc = editor.state.doc
  editor.commands.setContent(after, { contentType: "markdown" })
  return { editor, before: beforeDoc, after: editor.state.doc }
}
const textAt = (doc: PMNode, r: { from: number; to: number }) => doc.textBetween(r.from, r.to)
const plan = (before: string, after: string): Replay | null => {
  const d = docsOf(before, after)
  return replayPlan(d.before, d.after)
}

afterEach(() => {
  while (editors.length) editors.pop()?.destroy()
})

describe("replayPlan", () => {
  it("narrows a one-sentence edit to the differing words", () => {
    const d = docsOf("Cost is low today. Next is fine.", "Cost is high today. Next is fine.")
    const after = d.after
    const r = replayPlan(d.before, after)
    expect(r).toHaveLength(1)
    expect(r?.[0].oldText).toBe("low")
    expect(textAt(after, r![0])).toBe("high")
  })

  it("plays edits in two paragraphs and a list item in document order", () => {
    const before = "# Title\n\nFirst para here.\n\n- item one\n- item two\n\nLast para here."
    const afterMd = "# Title\n\nFirst note here.\n\n- item one\n- item three\n\nLast word here."
    const d = docsOf(before, afterMd)
    const after = d.after
    const r = replayPlan(d.before, after)
    expect(r?.map((x) => [x.oldText, textAt(after, x)])).toEqual([
      ["para", "note"],
      ["two", "three"],
      ["para", "word"],
    ])
    expect(r!.map((x) => x.from)).toEqual([...r!.map((x) => x.from)].sort((a, b) => a - b))
  })

  it("plays each changed place of one paragraph on its own", () => {
    const d = docsOf(
      "Solar output is highest around noon in the summer months of the year.",
      "Wind output is highest around noon in the summer months of the decade.",
    )
    const r = replayPlan(d.before, d.after)
    expect(r?.map((x) => [x.oldText, textAt(d.after, x)])).toEqual([
      ["Solar", "Wind"],
      ["year", "decade"],
    ])
  })

  it("plays an edited word inside a blockquote", () => {
    const d = docsOf(
      "Intro stays.\n\n> Cost is low today.",
      "Intro stays.\n\n> Cost is high today.",
    )
    const r = replayPlan(d.before, d.after)
    expect(r?.map((x) => [x.oldText, textAt(d.after, x)])).toEqual([["low", "high"]])
  })

  it("plays neighbouring changed words as one place", () => {
    const d = docsOf("Cost is very low today.", "Cost is quite high today.")
    const r = replayPlan(d.before, d.after)
    expect(r?.map((x) => [x.oldText, textAt(d.after, x)])).toEqual([["very low", "quite high"]])
  })

  it.each([
    ["above", "Batteries shift demand.\n\nCost is high today.", 0],
    ["below", "Cost is high today.\n\nBatteries shift demand.", 1],
  ])("types a paragraph inserted %s an edited one and plays only the edited word", (_n, md, at) => {
    const d = docsOf("Cost is low today.", md)
    const r = replayPlan(d.before, d.after)
    const expected = [["low", "high"]]
    expected.splice(at, 0, ["", "Batteries shift demand."])
    expect(r?.map((x) => [x.oldText, textAt(d.after, x)])).toEqual(expected)
  })

  it("types an added paragraph with no old text", () => {
    const d = docsOf("Keep this one.", "Keep this one.\n\nBrand new paragraph.")
    const after = d.after
    const r = replayPlan(d.before, after)
    expect(r).toHaveLength(1)
    expect(r?.[0].oldText).toBe("")
    expect(textAt(after, r![0])).toBe("Brand new paragraph.")
  })

  it("selects a removed paragraph and leaves an empty range", () => {
    const r = plan("Keep this one.\n\nGone paragraph.", "Keep this one.")
    expect(r).toHaveLength(1)
    expect(r?.[0].oldText).toBe("Gone paragraph.")
    expect(r?.[0].from).toBe(r?.[0].to)
  })

  it("plays nothing for a removed blank paragraph", () => {
    const { editor, after } = docsOf("", "Keep this one.")
    editor.commands.insertContentAt(after.content.size, { type: "paragraph" })
    const withBlank = editor.state.doc
    expect(withBlank.childCount).toBe(after.childCount + 1)
    expect(replayPlan(withBlank, after)).toBeNull()
  })

  it("returns null when nothing changed", () => {
    expect(plan("Same text.", "Same text.")).toBeNull()
  })

  it.each([
    ["a changed chart", '::chart{source="a" form="bar"}', '::chart{source="b" form="bar"}'],
    ["a changed callout", "> [!NOTE]\n> One.", "> [!NOTE]\n> Two."],
    ["a changed table", "| a | b |\n|---|---|\n| 1 | 2 |", "| a | b |\n|---|---|\n| 1 | 3 |"],
  ])("returns null for %s", (_name, a, b) => {
    expect(plan(`Intro stays.\n\n${a}`, `Intro stays.\n\n${b}`)).toBeNull()
  })

  it("returns null when a changed paragraph holds a reference chip", () => {
    const ref = ':run{id="11111111-1111-4111-8111-111111111111"}'
    expect(plan(`Intro stays.\n\nSee ${ref} now.`, `Intro stays.\n\nSee ${ref} later.`)).toBeNull()
  })

  it("returns null for a rewrite that keeps only the title", () => {
    expect(plan("# Title\n\nOld body words.", "# Title\n\nCompletely different prose.")).toBeNull()
  })

  it("returns null for a rewrite that keeps only the title above a trailing list", () => {
    expect(
      plan(
        "# Title\n\nOld body words.\n\n- alpha item",
        "# Title\n\nCompletely different prose.\n\n- zeta thing",
      ),
    ).toBeNull()
  })

  it("returns null for a rewrite whose paragraphs share only an opening word", () => {
    expect(
      plan(
        "# Grid costs\n\nThe network is cheap today.\n\nWind sets prices at noon.",
        "# Solar outlook\n\nThe panels double by summer!\n\nBatteries shift evening demand",
      ),
    ).toBeNull()
  })

  it("returns null for a rewrite that keeps only a divider", () => {
    const before = "# Grid costs\n\nThe network is cheap today.\n\n---\n\nWind sets prices at noon."
    const after =
      "# Solar outlook\n\nPanels double by summer!\n\n---\n\nBatteries shift evening demand"
    expect(plan(before, after)).toBeNull()
  })

  it("returns null for a rewrite that reuses one short bullet", () => {
    const before =
      "# Grid costs\n\nThe network is cheap today.\n\nWind sets prices at noon.\n\n- See appendix"
    const after =
      "# Solar outlook\n\nPanels double by summer!\n\nBatteries shift evening demand\n\n- See appendix"
    expect(plan(before, after)).toBeNull()
  })

  it("plans a paragraph added under a lone chart", () => {
    const chart = '::chart{source="a" form="bar"}'
    expect(plan(`# Title\n\n${chart}`, `# Title\n\n${chart}\n\nWind leads.`)).toHaveLength(1)
  })

  it("plans a sentence appended to the only paragraph", () => {
    expect(plan("Cost is low.", "Cost is low. Wind sets the price at noon.")).toHaveLength(1)
  })

  it("plans an edit next to an unchanged chart", () => {
    const chart = '::chart{source="a" form="bar"}'
    const after = `Cost is high today.\n\n${chart}`
    const d = docsOf(`Cost is low today.\n\n${chart}`, after)
    const r = replayPlan(d.before, d.after)
    expect(r?.map((x) => [x.oldText, textAt(d.after, x)])).toEqual([["low", "high"]])
  })

  it("plans an inserted paragraph between unchanged ones", () => {
    const d = docsOf("First stays.\n\nLast stays.", "First stays.\n\nMiddle is new.\n\nLast stays.")
    const r = replayPlan(d.before, d.after)
    expect(r?.map((x) => [x.oldText, textAt(d.after, x)])).toEqual([["", "Middle is new."]])
  })

  it("returns null when several hundred paragraphs change", () => {
    const report = (word: string) =>
      Array.from({ length: 320 }, (_, i) => `Bus ${i} is ${word} today.`).join("\n\n")
    expect(plan(report("low"), report("high"))).toBeNull()
  })

  it("returns null when filling an empty report", () => {
    expect(plan("", "# Title\n\nSome text.")).toBeNull()
  })
})

describe("replay playback", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "setTimeout"] })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  const BEFORE = "Cost is low today. Next is fine."
  const AFTER = "Cost is high today. Next is fine."
  function started(before = BEFORE, after = AFTER) {
    const { editor, before: beforeDoc, after: afterDoc } = docsOf(before, after)
    const r = replayPlan(beforeDoc, afterDoc)
    expect(r).not.toBeNull()
    startReplay(editor, r!)
    return editor
  }
  const caret = (e: Editor) => e.view.dom.querySelectorAll(".agent-caret")
  const decorated = (e: Editor) => e.view.dom.querySelectorAll("[class*='agent-caret']")

  it("shows the old text selected first, then the caret behind typed text", () => {
    const editor = started()
    expect(caret(editor)).toHaveLength(1)
    expect(editor.view.dom.querySelector(".agent-caret-old")?.textContent).toBe("low")
    expect(editor.view.dom.querySelector(".agent-caret-tag")?.textContent).toBe("Agent")
    expect(editor.view.dom.querySelector(".agent-caret-hidden")?.textContent).toBe("high")
    vi.advanceTimersByTime(690)
    expect(editor.view.dom.querySelector(".agent-caret-old")).toBeNull()
    expect(editor.view.dom.querySelector(".agent-caret-hidden")?.textContent).toBe("igh")
    expect(caret(editor)).toHaveLength(1)
  })

  it("keeps the full new text in the document at every step", () => {
    const editor = started()
    for (let t = 0; t < 2400; t += 50) {
      expect(editorMarkdown(editor)).toContain("Cost is high today.")
      vi.advanceTimersByTime(50)
    }
  })

  it("keeps the old text of a later place, unselected, until its turn", () => {
    const editor = started(
      "Solar output is highest in summer months of the year.",
      "Wind output is highest in summer months of the decade.",
    )
    const shown = editor.view.dom.cloneNode(true) as HTMLElement
    shown.querySelectorAll(".agent-caret-hidden, .agent-caret-tag").forEach((n) => n.remove())
    expect(shown.textContent).toBe("Solar output is highest in summer months of the year.")
    expect(shown.querySelectorAll(".agent-caret-old")).toHaveLength(1)
  })

  it("leaves no decoration at the end and never touches the history or selection", () => {
    const editor = started()
    const selection = editor.state.selection.toJSON()
    const depth = undoDepth(editor.state)
    vi.advanceTimersByTime(2100)
    expect(decorated(editor)).toHaveLength(0)
    expect(editor.state.selection.toJSON()).toEqual(selection)
    expect(undoDepth(editor.state)).toBe(depth)
  })

  it("ends a very long edit within 2000 ms", () => {
    const longOld = Array.from({ length: 5 }, (_, i) => `Old paragraph ${i} ${"x ".repeat(200)}`)
    const keep = "Keep these words. ".repeat(400).trim()
    const longNew = longOld.map((_p, i) => `New paragraph ${i} ${"y ".repeat(200)}`)
    const editor = started(
      `${keep}\n\n${longOld.join("\n\n")}`,
      `${keep}\n\n${longNew.join("\n\n")}`,
    )
    vi.advanceTimersByTime(1900)
    expect(decorated(editor).length).toBeGreaterThan(0)
    vi.advanceTimersByTime(100)
    expect(decorated(editor)).toHaveLength(0)
  })

  it("ends at once on typing and keeps the edit", () => {
    const editor = started()
    vi.advanceTimersByTime(100)
    editor.view.dom.dispatchEvent(new KeyboardEvent("keydown", { key: "a", bubbles: true }))
    expect(decorated(editor)).toHaveLength(0)
    expect(editorMarkdown(editor)).toContain("Cost is high today.")
  })

  it("ends at once when the document changes", () => {
    const editor = started()
    editor.commands.insertContentAt(editor.state.doc.content.size - 1, "!")
    expect(decorated(editor)).toHaveLength(0)
    expect(editorMarkdown(editor)).toContain("Cost is high today.")
  })

  it("plays to the end when a plugin is registered in the middle", () => {
    const editor = started()
    vi.advanceTimersByTime(100)
    editor.registerPlugin(new Plugin({ key: new PluginKey("other") }))
    vi.advanceTimersByTime(2100)
    expect(decorated(editor)).toHaveLength(0)
  })

  it("ends at once on endReplay and on destroy", () => {
    const editor = started()
    endReplay(editor)
    expect(decorated(editor)).toHaveLength(0)
    const other = started()
    other.destroy()
    vi.advanceTimersByTime(100)
    expect(vi.getTimerCount()).toBe(0)
  })
})
