/**
 * Rewrites the editor JSON before the serializer sees it, for what the serializer gets wrong
 * on its own. Text never escapes `$` or `=`, so a `$` the user typed that would open math on
 * the next load, or an `=` that would open a highlight or a `==` chip, is swapped for a
 * sentinel here and written out as `\$` or `\=`. And the serializer closes every
 * mark before an inline atom and reopens it after, so a mark over `a $x$ b` would write
 * `**a **$x$** b**`, where the space inside the delimiters stops it reading back as bold.
 */
import type { JSONContent } from "@tiptap/core"
import { opensMath } from "./math-node"
import { OPAQUE_INLINE_NAME, opensEquals } from "./opaque-inline"

/** `next` is a cheap test on the following char, so most delimiters skip the full check. */
const ESCAPES: Record<
  string,
  { escaped: string; next: (c: string | undefined) => boolean; opens: (src: string) => boolean }
> = {
  $: { escaped: "\\$", next: (c) => c !== undefined && !/\s/.test(c), opens: opensMath },
  "=": { escaped: "\\=", next: (c) => c === "=", opens: opensEquals },
}

type Sentinels = Record<string, string>

// ponytail: how far an opener check looks ahead, so a long line saves in linear time. A typed
// span longer than this stays unescaped and reloads as a chip or highlight with the same source.
const LOOKAHEAD = 512

const hasMark = (node: JSONContent, type: string) => (node.marks ?? []).some((m) => m.type === type)
const isCode = (node: JSONContent) => hasMark(node, "code")

const mathSource = (node: JSONContent) => `$${(node.attrs?.latex ?? "") as string}$`

/**
 * The inline row as the serializer writes it, near enough for the dollar and `==` rules: text
 * with its backslashes doubled, chips as their raw source, a hard break as a newline. `free`
 * marks a text `$` or `=` that may still be escaped. `forced` holds each highlighted `=` that
 * would end the highlight early, one next to another `=` or at the text's edge. Mark
 * delimiters are left out.
 */
function inlineModel(nodes: JSONContent[]): {
  chars: string[]
  free: boolean[]
  forced: number[]
} {
  const chars: string[] = []
  const free: boolean[] = []
  const forced: number[] = []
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
      else {
        const cs = [...text]
        const lit = hasMark(node, "highlight")
        cs.forEach((c, k) => {
          const edge = k === 0 || k === cs.length - 1 || cs[k - 1] === "=" || cs[k + 1] === "="
          if (lit && c === "=" && edge) forced.push(chars.length)
          push(c === "\\" ? "\\\\" : c, true)
        })
      }
    } else if (node.type === OPAQUE_INLINE_NAME) push((node.attrs?.raw ?? "") as string, false)
    else if (node.type === "inlineMath") push(mathSource(node), false)
    else if (node.type === "hardBreak") push("\n", false)
    else push("x", false)
  }
  return { chars, free, forced }
}

/**
 * Swaps for its sentinel each text `$` or `=` that opens a span, and each forced `=`. Right to
 * left, so each check sees the escapes already decided after it.
 */
function escapeOpeners(nodes: JSONContent[], sentinels: Sentinels): JSONContent[] {
  const { chars, free, forced } = inlineModel(nodes)
  const escaped = new Set(forced)
  for (const i of forced) chars[i] = ESCAPES["="].escaped
  for (let i = chars.length - 1; i >= 0; i--) {
    const escape = free[i] ? ESCAPES[chars[i]] : undefined
    if (!escape?.next(chars[i + 1]?.[0])) continue
    if (!escape.opens(chars.slice(i, i + LOOKAHEAD).join(""))) continue
    chars[i] = escape.escaped
    escaped.add(i)
  }
  if (escaped.size === 0) return nodes

  let pos = 0
  return nodes.map((node) => {
    if (node.type !== "text") {
      pos += node.type === OPAQUE_INLINE_NAME ? [...((node.attrs?.raw ?? "") as string)].length : 1
      if (node.type === "inlineMath") pos += [...mathSource(node)].length - 1
      return node
    }
    let text = ""
    for (const c of node.text ?? "") {
      text += escaped.has(pos) ? sentinels[c] : c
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

function prepare(node: JSONContent, sentinels: Sentinels): JSONContent {
  if (!node.content) return node
  if (node.type === "codeBlock") return node
  const content = node.content.map((child) => prepare(child, sentinels))
  const inline = content.some((child) => child.type === "text")
  return {
    ...node,
    content: inline ? escapeOpeners(loosenMarksAtAtoms(content), sentinels) : content,
  }
}

/** Serializes `doc` with the fixes above. */
export function serializeForSave(
  doc: JSONContent,
  serialize: (doc: JSONContent) => string,
): string {
  // Private-use chars the doc does not hold, so only the sentinels placed here get replaced.
  const taken = JSON.stringify(doc)
  const sentinels: Sentinels = {}
  let code = 0xe000
  for (const c of Object.keys(ESCAPES)) {
    while (taken.includes(String.fromCharCode(code))) code++
    sentinels[c] = String.fromCharCode(code++)
  }
  let markdown = serialize(prepare(doc, sentinels))
  for (const [c, sentinel] of Object.entries(sentinels)) {
    markdown = markdown.replaceAll(sentinel, ESCAPES[c].escaped)
  }
  return markdown
}
