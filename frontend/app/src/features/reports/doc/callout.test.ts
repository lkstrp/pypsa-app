/**
 * The GitHub-alert DOM shape `calloutNode`'s `renderHTML` produces. Markdown round trip is
 * covered separately in `roundtrip.test.ts`, since serialization goes through
 * `renderMarkdown`, never the DOM.
 */
import { describe, expect, it } from "vitest"
import { CALLOUT_KINDS } from "./callout"
import { newReportEditor } from "./editor"

describe("calloutNode rendering", () => {
  it("renders a warning callout carrying its kind and a visible label", () => {
    const editor = newReportEditor({ content: "> [!WARNING]\n> Careful now.", editable: true })
    const el = editor.view.dom.querySelector('[data-type="calloutNode"]')
    expect(el).not.toBeNull()
    expect(el?.getAttribute("data-kind")).toBe("warning")
    expect(el?.querySelector(".report-callout-label")?.textContent).toContain("Warning")
    expect(el?.querySelector(".report-callout-body")?.textContent).toContain("Careful now.")
    editor.destroy()
  })

  it("renders the icon in the SVG namespace, not as an inert HTML element", () => {
    const editor = newReportEditor({ content: "> [!WARNING]\n> Careful now.", editable: true })
    const svg = editor.view.dom.querySelector('[data-type="calloutNode"] .report-callout-label svg')
    expect(svg?.namespaceURI).toBe("http://www.w3.org/2000/svg")
    const path = svg?.querySelector("path")
    expect(path?.namespaceURI).toBe("http://www.w3.org/2000/svg")
    editor.destroy()
  })

  it.each(CALLOUT_KINDS)(
    "labels a %s callout and keeps the body inside the content wrapper",
    (kind) => {
      const editor = newReportEditor({
        content: `> [!${kind.toUpperCase()}]\n> Body text.`,
        editable: true,
      })
      const el = editor.view.dom.querySelector('[data-type="calloutNode"]')
      expect(el?.getAttribute("data-kind")).toBe(kind)
      expect(el?.querySelector(".report-callout-label svg")).not.toBeNull()
      expect(el?.querySelector(".report-callout-body")).not.toBeNull()
      editor.destroy()
    },
  )

  it.each([
    ["note", "info", "Note"],
    ["tip", "success", "Tip"],
    ["warning", "warning", "Warning"],
    ["caution", "destructive", "Caution"],
    ["important", "neutral", "Important"],
  ])("renders a %s callout with tone %s and the label %s", (kind, tone, label) => {
    const editor = newReportEditor({
      content: `> [!${kind.toUpperCase()}]\n> Body.`,
      editable: true,
    })
    const el = editor.view.dom.querySelector('[data-type="calloutNode"]')
    expect(el?.getAttribute("data-tone")).toBe(tone)
    expect(el?.querySelector(".report-callout-label")?.textContent).toBe(label)
    editor.destroy()
  })

  it("gives no two kinds the same icon", () => {
    const icons = CALLOUT_KINDS.map((kind) => {
      const editor = newReportEditor({
        content: `> [!${kind.toUpperCase()}]\n> Body.`,
        editable: true,
      })
      const svg = editor.view.dom.querySelector(".report-callout-label svg")?.innerHTML
      editor.destroy()
      return svg
    })
    expect(icons.every(Boolean)).toBe(true)
    expect(new Set(icons).size).toBe(CALLOUT_KINDS.length)
  })

  it("does not touch a plain blockquote", () => {
    const editor = newReportEditor({ content: "> Just a quote.", editable: true })
    expect(editor.view.dom.querySelector('[data-type="calloutNode"]')).toBeNull()
    expect(editor.view.dom.querySelector("blockquote")).not.toBeNull()
    editor.destroy()
  })
})
