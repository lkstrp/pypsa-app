/**
 * The markdown round trip seam, `newReportEditor` parses a markdown string
 * into an editor, `editorMarkdown` serializes it back out. Every later task
 * (persistence, node views, toolbar commands) reads or writes through these
 * two functions rather than touching the editor's JSON directly.
 */
import { Editor, type EditorOptions, type JSONContent } from "@tiptap/core"
import type { AtPickerOptions } from "../at-items"
import { reportExtensions } from "./extensions"
import { OPAQUE_NAME } from "./opaque-block"
import { serializeForSave } from "./save-prep"

/** The document of a body the parser fails on, which shows it and saves it back unchanged. */
function sourceDoc(error: unknown, raw: string): JSONContent {
  console.warn("Report body failed to parse, opened as source", error)
  return { type: "doc", content: [{ type: OPAQUE_NAME, attrs: { raw, wholeBody: true } }] }
}

export function newReportEditor(opts: {
  content: string
  editable: boolean
  onUpdate?: (editor: Editor) => void
  placeholder?: string
  /** Opts into the `/` block menu, see `reportExtensions` for why it's off by default. */
  slashMenu?: boolean
  /** Opts into the `@` reference picker, see `reportExtensions` for why it's off by default. */
  atPicker?: AtPickerOptions
  /** The project charts render against; without it a chart node shows no canvas. */
  projectId?: string
  /** The report's id, for Adjust in chat. */
  getReportId?: () => string | undefined
}): Editor {
  const { content, editable, onUpdate, placeholder, slashMenu, atPicker, projectId, getReportId } =
    opts
  const create = (body: Pick<EditorOptions, "content" | "contentType">) =>
    new Editor({
      extensions: reportExtensions({
        placeholder,
        slashMenu,
        atPicker,
        projectId,
        getReportId,
      }),
      ...body,
      editable,
      editorProps: { attributes: { "aria-label": "Report body" } },
      onUpdate: ({ editor }) => onUpdate?.(editor),
    })
  try {
    return create({ content, contentType: "markdown" })
  } catch (error) {
    return create({ content: sourceDoc(error, content) })
  }
}

/** Replaces the whole body of `editor`, as source if the markdown fails to parse. */
export function setReportMarkdown(
  editor: Editor,
  markdown: string,
  { emitUpdate }: { emitUpdate: boolean },
): void {
  try {
    editor.commands.setContent(markdown, { contentType: "markdown", emitUpdate })
  } catch (error) {
    editor.commands.setContent(sourceDoc(error, markdown), { emitUpdate })
  }
}

// A line that may open a fenced code block, and one that may close it with nothing after the run.
const FENCE_OPENER = /^(?:`{3,}|~{3,})/gm
const FENCE_CLOSER = /\n(`{3,}|~{3,})[ \t]*$/gm

const fenceKey = (char: string, length: number) => length * 2 + (char === "~" ? 1 : 0)

// Collapses blank lines outside code fences, a fence closing on the longest run of its opener that
// has a closing line.
// It runs on the final markdown, so it also reaches into an unrecognized directive's raw body.
function collapseBlankLines(text: string): string {
  // The closing lines of each run, the last one first.
  const closers = new Map<number, { at: number; end: number }[]>()
  for (const match of [...text.matchAll(FENCE_CLOSER)].reverse()) {
    const key = fenceKey(match[1][0], match[1].length)
    const found = closers.get(key) ?? []
    found.push({ at: match.index, end: match.index + match[0].length })
    closers.set(key, found)
  }

  const collapse = (part: string) => part.replace(/\n{3,}/g, "\n\n")
  let out = ""
  let last = 0
  let newline = -1
  for (const match of text.matchAll(FENCE_OPENER)) {
    if (match.index < last) continue
    if (newline < match.index) newline = text.indexOf("\n", match.index)
    if (newline === -1) break
    for (let length = match[0].length; length >= 3; length--) {
      const found = closers.get(fenceKey(match[0][0], length))
      // At least one line lies between, and openers only move down.
      while (found?.length && found[found.length - 1].at <= newline) found.pop()
      const closer = found?.[found.length - 1]
      if (!closer) continue
      out += collapse(text.slice(last, match.index)) + text.slice(match.index, closer.end)
      last = closer.end
      break
    }
  }
  return out + collapse(text.slice(last))
}

export function editorMarkdown(editor: Editor): string {
  const json = editor.getJSON()
  // A body that failed to parse is returned as is, past the empty paragraphs the editor appends.
  const [first, ...rest] = json.content ?? []
  if (first?.attrs?.wholeBody && rest.every((n) => n.type === "paragraph" && !n.content))
    return first.attrs.raw as string
  // The table serializer pads a leading and trailing newline onto every table, growing the
  // gap around it by one blank line per save. Collapsing runs of 3+ newlines outside fenced
  // code keeps a save idempotent, and trim drops the stray blank line the serializer leaves
  // at the document's own start/end.
  const markdown = serializeForSave(json, (doc) => editor.markdown!.serialize(doc))
  return collapseBlankLines(markdown).trim()
}
