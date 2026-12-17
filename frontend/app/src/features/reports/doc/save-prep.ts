/**
 * Rewrites the editor JSON before the serializer sees it, for what the serializer gets wrong
 * on its own. Text never escapes `$` or `=`, so a `$` the user typed that would open math on
 * the next load, or an `=` that would open a highlight or a `==` chip, is swapped for a
 * sentinel here and written out as `\$` or `\=`. And the serializer closes every
 * mark before an inline atom and reopens it after, so a mark over `a $x$ b` would write
 * `**a **$x$** b**`, where the space inside the delimiters stops it reading back as bold.
 */
import type { JSONContent } from "@tiptap/core"
import { OPAQUE_INLINE_NAME, opensEquals, opensMath } from "./opaque-inline"

const ESCAPES: Record<
  string,
  { sentinel: string; escaped: string; opens: (src: string) => boolean }
> = {
  $: { sentinel: "\uE000", escaped: "\\$", opens: opensMath },
  "=": { sentinel: "\uE001", escaped: "\\=", opens: opensEquals },
}

const isCode = (node: JSONContent) => (node.marks ?? []).some((m) => m.type === "code")

/**
 * The inline row as the serializer writes it, near enough for the dollar and `==` rules: text
 * with its backslashes doubled, chips as their raw source, a hard break as a newline. `free`
 * marks a text `$` or `=` that may still be escaped. Mark delimiters are left out.
 */
function inlineModel(nodes: JSONContent[]): { chars: string[]; free: boolean[] } {
  const chars: string[] = []
  const free: boolean[] = []
  const push = (s: string, isFree: boolean) => {
    for (const c of s) {
      chars.push(c)
      free.push(isFree && c in ESCAPES)
    }
  }
  for (const node of nodes) {
    if (node.type === "text") {
      const text = node.text ?? ""
      if (isCode(node)) push(text, false)
      else for (const c of text) push(c === "\\" ? "\\\\" : c, true)
    } else if (node.type === OPAQUE_INLINE_NAME) push((node.attrs?.raw ?? "") as string, false)
    else if (node.type === "hardBreak") push("\n", false)
    else push("x", false)
  }
  return { chars, free }
}

/**
 * Swaps for its sentinel each text `$` or `=` that opens a span. Right to left, so each check
 * sees the escapes already decided after it.
 */
function escapeOpeners(nodes: JSONContent[]): JSONContent[] {
  const { chars, free } = inlineModel(nodes)
  const escaped = new Set<number>()
  for (let i = chars.length - 1; i >= 0; i--) {
    const escape = free[i] ? ESCAPES[chars[i]] : undefined
    if (!escape || !escape.opens(chars.slice(i).join(""))) continue
    chars[i] = escape.escaped
    escaped.add(i)
  }
  if (escaped.size === 0) return nodes

  let pos = 0
  return nodes.map((node) => {
    if (node.type !== "text") {
      pos += node.type === OPAQUE_INLINE_NAME ? [...((node.attrs?.raw ?? "") as string)].length : 1
      return node
    }
    let text = ""
    for (const c of node.text ?? "") {
      text += escaped.has(pos) ? ESCAPES[c].sentinel : c
      pos += !isCode(node) && c === "\\" ? 2 : 1
    }
    return { ...node, text }
  })
}

/** Moves whitespace next to an inline atom out of the text's marks, code kept. */
function loosenMarksAtAtoms(nodes: JSONContent[]): JSONContent[] {
  const atom = (node: JSONContent | undefined) => node !== undefined && node.type !== "text"
  return nodes.flatMap((node, i) => {
    const marks = node.marks ?? []
    if (node.type !== "text" || marks.every((m) => m.type === "code")) return [node]
    const text = node.text ?? ""
    const lead = atom(nodes[i - 1]) ? /^\s*/.exec(text)![0].length : 0
    const trail = atom(nodes[i + 1]) ? /\s*$/.exec(text.slice(lead))![0].length : 0
    if (lead === 0 && trail === 0) return [node]
    const bare = marks.filter((m) => m.type === "code")
    const piece = (t: string, m: typeof marks) =>
      t ? [{ ...node, text: t, marks: m.length ? m : undefined }] : []
    return [
      ...piece(text.slice(0, lead), bare),
      ...piece(text.slice(lead, text.length - trail), marks),
      ...piece(text.slice(text.length - trail), bare),
    ]
  })
}

function prepare(node: JSONContent): JSONContent {
  if (!node.content) return node
  if (node.type === "codeBlock") return node
  const content = node.content.map(prepare)
  const inline = content.some((child) => child.type === "text")
  return {
    ...node,
    content: inline ? escapeOpeners(loosenMarksAtAtoms(content)) : content,
  }
}

/** Serializes `doc` with the fixes above. */
export function serializeForSave(
  doc: JSONContent,
  serialize: (doc: JSONContent) => string,
): string {
  let markdown = serialize(prepare(doc))
  for (const { sentinel, escaped } of Object.values(ESCAPES)) {
    markdown = markdown.replaceAll(sentinel, escaped)
  }
  return markdown
}
