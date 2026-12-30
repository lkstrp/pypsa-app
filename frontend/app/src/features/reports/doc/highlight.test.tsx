/** Code block highlighting on the rendered DOM, grammars load for real so assertions wait. */
import { waitFor } from "@testing-library/react"
import { Editor } from "@tiptap/core"
import { Plugin, PluginKey } from "@tiptap/pm/state"
import { EditorContent } from "@tiptap/react"
import StarterKit from "@tiptap/starter-kit"
import { DecorationSet } from "@tiptap/pm/view"
import { afterEach, describe, expect, it, vi } from "vitest"
import { renderApp, stubFetch } from "@/test/query-harness"
import { newReportEditor, setReportMarkdown } from "./editor"
import { CodeHighlight, highlightLanguage } from "./highlight"

const STYLED = 'pre span[style*="--shiki-dark"]'

function mount(markdown: string) {
  const editor = newReportEditor({ content: markdown, editable: true })
  const utils = renderApp(<EditorContent editor={editor} />, { stub: stubFetch() })
  return { editor, ...utils }
}

/**
 * An editor over a fake loader, on languages no other test loads for real since a loaded grammar
 * is never requested.
 */
function mountFake(...languages: string[]) {
  const loads = new Map<string, (usable: boolean) => void>()
  const loadLanguage = vi.fn(
    (lang: string) => new Promise<boolean>((resolve) => loads.set(lang, resolve)),
  )
  const editor = new Editor({
    extensions: [StarterKit, CodeHighlight.configure({ loadLanguage })],
    content: { type: "doc", content: languages.map(codeBlock) },
  })
  const refreshes: unknown[] = []
  editor.on("transaction", ({ transaction }) => {
    const meta = transaction.getMeta("codeHighlight$") as { refresh: string[] } | undefined
    if (meta) refreshes.push(meta.refresh)
  })
  const finish = async (lang: string, usable = true) => {
    loads.get(lang)!(usable)
    await vi.advanceTimersByTimeAsync(0)
  }
  return { editor, loadLanguage, refreshes, finish }
}

function codeBlock(language: string) {
  return { type: "codeBlock", attrs: { language }, content: [{ type: "text", text: "x = 1" }] }
}

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe("highlightLanguage", () => {
  it.each([
    ["{python}", "python"],
    ["{python} echo=false", "python"],
    ["Python", "python"],
    ["", null],
    [null, null],
  ])("%j gives %j", (language, expected) => {
    expect(highlightLanguage(language)).toBe(expected)
  })
})

describe("CodeHighlight", () => {
  it("highlights a python block", async () => {
    const { container, editor } = mount('```python\nprint("hi")\n```')

    await waitFor(() => expect(container.querySelector(STYLED)).not.toBeNull())
    editor.destroy()
  })

  it("highlights a code cell the same way", async () => {
    const { container, editor } = mount('```{python}\nprint("hi")\n```')

    await waitFor(() => expect(container.querySelector(STYLED)).not.toBeNull())
    editor.destroy()
  })

  it("leaves an unknown language plain without logging", async () => {
    const error = vi.spyOn(console, "error")
    const { container, editor } = mount("```nosuchlang\nx = 1\n```")

    // A known block in the same doc proves the refresh ran for the unknown one too.
    editor.commands.insertContentAt(editor.state.doc.content.size, {
      type: "codeBlock",
      attrs: { language: "python" },
      content: [{ type: "text", text: "x = 1" }],
    })
    await waitFor(() => expect(container.querySelectorAll(STYLED).length).toBeGreaterThan(0))
    expect(container.querySelector('pre:first-of-type span[style*="--shiki"]')).toBeNull()
    expect(error).not.toHaveBeenCalled()
    editor.destroy()
  })

  it("highlights after a reconfigure re-creates the plugin view before the grammar loads", async () => {
    const { container, editor } = mount("```rust\nfn main() {}\n```")

    editor.registerPlugin(new Plugin({ key: new PluginKey("reconfigure") }))

    await waitFor(() => expect(container.querySelector(STYLED)).not.toBeNull())
    editor.destroy()
  })

  it("highlights text appended to a highlighted block", async () => {
    const { container, editor } = mount("```python\nx = 1\n```")
    await waitFor(() => expect(container.querySelector(STYLED)).not.toBeNull())

    const end = editor.state.doc.firstChild!.nodeSize - 1
    editor.commands.insertContentAt(end, { type: "text", text: "\nimport os" })

    await waitFor(() => {
      const spans = [...container.querySelectorAll(STYLED)]
      expect(spans.some((span) => span.textContent === "import")).toBe(true)
    })
    editor.destroy()
  })
})

describe("CodeHighlight grammar loads", () => {
  it("requests each language once over many blocks and edits", () => {
    const { editor, loadLanguage } = mountFake("go", "go", "lua", "{go}")

    editor.commands.insertContentAt(1, "a")
    editor.commands.insertContentAt(editor.state.doc.content.size, codeBlock("Lua"))

    expect(loadLanguage.mock.calls).toEqual([["go"], ["lua"]])
    editor.destroy()
  })

  it("sends one refresh for grammars that load together", async () => {
    vi.useFakeTimers()
    const languages = ["go", "lua", "zig", "toml", "yaml"]
    const { editor, refreshes, finish } = mountFake(...languages)

    for (const lang of languages) await finish(lang)
    await vi.advanceTimersByTimeAsync(50)

    expect(refreshes).toEqual([languages])
    editor.destroy()
  })

  it("sends a refresh each for grammars that load far apart", async () => {
    vi.useFakeTimers()
    const { editor, refreshes, finish } = mountFake("go", "lua")

    await finish("go")
    await vi.advanceTimersByTimeAsync(500)
    await finish("lua")
    await vi.advanceTimersByTimeAsync(500)

    expect(refreshes).toEqual([["go"], ["lua"]])
    editor.destroy()
  })

  it("decorates the blocks of the loaded languages and no others", async () => {
    vi.useFakeTimers()
    const { editor, finish } = mountFake("go", "lua", "go")
    // A block is noted as pending when it is reached without a grammar, which a fake load leaves out.
    const { codeHighlight } = editor.storage as unknown as {
      codeHighlight: { pending: Set<string> }
    }
    const reached = vi.spyOn(codeHighlight.pending, "add")

    await finish("go")
    await vi.advanceTimersByTimeAsync(50)

    expect(reached.mock.calls).toEqual([["go"], ["go"]])
    editor.destroy()
  })

  it("adds the decorations of many blocks in one change", async () => {
    const { container, editor } = mount("```python\nx = 1\n```")
    await waitFor(() => expect(container.querySelector(STYLED)).not.toBeNull())
    const added = vi.spyOn(DecorationSet.prototype, "add")

    setReportMarkdown(editor, "```python\nx = 1\n```\n\n".repeat(3), { emitUpdate: false })

    const filled = added.mock.calls.filter(([, decorations]) => decorations.length > 0)
    expect(filled).toHaveLength(1)
    expect(container.querySelectorAll("pre")).toHaveLength(3)
    editor.destroy()
  })

  it("sends no refresh for a failing language and leaves it plain", async () => {
    vi.useFakeTimers()
    const { editor, loadLanguage, refreshes, finish } = mountFake("lua")

    await finish("lua", false)
    await vi.advanceTimersByTimeAsync(500)
    editor.commands.insertContentAt(1, "a")

    expect(refreshes).toEqual([])
    expect(loadLanguage).toHaveBeenCalledTimes(1)
    expect(editor.view.dom.querySelector("pre span")).toBeNull()
    editor.destroy()
  })

  it("applies a load that ends while no view exists", async () => {
    vi.useFakeTimers()
    const { editor, loadLanguage, refreshes, finish } = mountFake("lua")

    editor.unmount()
    await finish("lua")
    await vi.advanceTimersByTimeAsync(500)
    editor.mount(document.createElement("div"))
    await vi.advanceTimersByTimeAsync(50)

    expect(refreshes).toEqual([["lua"]])
    expect(loadLanguage).toHaveBeenCalledTimes(1)
    editor.destroy()
  })
})
