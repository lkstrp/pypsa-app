/**
 * Rewrites the editor JSON before the serializer sees it, for what the serializer gets wrong
 * on its own. Text never escapes `$` or `=`, so a `$` the user typed that would open math on
 * the next load, or an `=` that would open a highlight or a `==` chip, is swapped for a
 * sentinel here and written out as `\$` or `\=`. Nor does text escape a block marker at the
 * start of a line, so a paragraph `2030. text` or `# text` would reload as a list or a heading, and
 * is written out as `2030\. text` or `\# text`. And the serializer closes every
 * mark before an inline atom and reopens it after, so a mark over `a $x$ b` would write
 * `**a **$x$** b**`, where the space inside the delimiters stops it reading back as bold.
 */
import type { JSONContent } from "@tiptap/core"
import { opensMath } from "./math-node"
import { OPAQUE_INLINE_NAME, opensEquals } from "./opaque-inline"
import { capWhitespace, replaceLongWhitespace } from "./report-marked"

/** `next` is a cheap test on the following char, so most delimiters skip the full check. */
const ESCAPES: Record<
  string,
  { escaped: string; next: (c: string | undefined) => boolean; opens: (src: string) => boolean }
> = {
  $: { escaped: "\\$", next: (c) => c !== undefined && !/\s/.test(c), opens: opensMath },
  "=": { escaped: "\\=", next: (c) => c === "=", opens: opensEquals },
}

const BACKSLASH = "\\"

type Sentinels = Record<string, string>

/** The whitespace runs taken out of code, each written as its index between two `mark` characters. */
interface HiddenRuns {
  mark: string
  runs: string[]
}

const hideRuns = (text: string, { mark, runs }: HiddenRuns) =>
  replaceLongWhitespace(text, (run) => `${mark}${runs.push(run) - 1}${mark}`)

const restoreRuns = (markdown: string, { mark, runs }: HiddenRuns) =>
  markdown.replace(
    new RegExp(`${mark}(\\d+)${mark}`, "g"),
    (_, index: string) => runs[Number(index)],
  )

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
    // `trimEnd`, since a `\s*$` pattern is quadratic on an inner run.
    const trail = atom(nodes[i + 1]) ? text.length - lead - text.slice(lead).trimEnd().length : 0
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

const linkOf = (node: JSONContent) => {
  const link = node.marks?.find((m) => m.type === "link")
  return link && JSON.stringify(link.attrs)
}

const FLANKING_MARKS = ["bold", "italic", "strike"]
const STARTS_AS_WORD = /^[^\s\p{P}\p{S}]/u
const ENDS_AS_WORD = /[^\s\p{P}\p{S}]$/u

/**
 * Whether the delimiter of a mark that only the word has lets `type` close or open next to the
 * code. The loader takes a `~` next to a `*` for a letter, and cannot split every run of `*`.
 */
function delimited(code: JSONContent, word: JSONContent, side: -1 | 1, type: string): boolean {
  const own = (...types: string[]) => types.some((m) => hasMark(word, m) && !hasMark(code, m))
  const shared = (m: string) => hasMark(word, m) && hasMark(code, m)
  const either = (m: string) => hasMark(word, m) || hasMark(code, m)
  if (either("bold") && either("italic") && (shared("bold") || shared("italic"))) return false
  const stars = own("bold", "italic")
  const others = own("underline", "highlight")
  if (type === "strike") return side === 1 ? stars || others : stars !== others
  return side === 1 ? others && !own("strike") : stars || others || own("strike")
}

/**
 * Drops bold, italic and strike from code that touches a word without them. Their delimiter would
 * sit between a backtick and a letter, where it reads back as text. A link that starts or ends there
 * puts its bracket next to the word instead, unless the mark runs on past the link's other end.
 * A mark that only the word has can put its delimiter there too.
 */
function dropMarksInsideWords(nodes: JSONContent[]): JSONContent[] {
  const touches = (word: JSONContent | undefined, edge: RegExp, type: string) =>
    word?.type === "text" && !isCode(word) && !hasMark(word, type) && edge.test(word.text ?? "")
  /** Whether a bracket or delimiter parts the code at `i` from the word before (-1) or after (1). */
  const separated = (i: number, side: -1 | 1, type: string) => {
    if (delimited(nodes[i], nodes[i + side], side, type)) return true
    const link = linkOf(nodes[i])
    const wordLink = linkOf(nodes[i + side])
    if (link === wordLink) return false
    if (wordLink || !link) return true
    // The mark ends at the word, so it can only run on the other way.
    let end = i
    while (nodes[end] && hasMark(nodes[end], type) && linkOf(nodes[end]) === link) end -= side
    return !nodes[end] || !hasMark(nodes[end], type)
  }
  return nodes.map((node, i) => {
    if (!isCode(node)) return node
    const inWord = (type: string) =>
      (touches(nodes[i - 1], ENDS_AS_WORD, type) && !separated(i, -1, type)) ||
      (touches(nodes[i + 1], STARTS_AS_WORD, type) && !separated(i, 1, type))
    const marks = node.marks?.filter((m) => !FLANKING_MARKS.includes(m.type) || !inWord(m.type))
    return { ...node, marks }
  })
}

const otherMarks = (node: JSONContent) =>
  JSON.stringify((node.marks ?? []).filter((m) => m.type !== "code"))

/**
 * Numbers the code marks of a row, so that code ends where another mark starts or ends. The
 * serializer keeps equal marks open, which would write that mark's delimiter inside the backticks.
 */
function splitCodeAtMarks(nodes: JSONContent[]): JSONContent[] {
  let part = 0
  return nodes.map((node, i) => {
    if (!isCode(node)) return node
    if (i > 0 && otherMarks(nodes[i - 1]) !== otherMarks(node)) part++
    const marks = node.marks?.map((m) => (m.type === "code" ? { ...m, attrs: { part } } : m))
    return { ...node, marks }
  })
}

const BULLET_OR_HEADING = /^ {0,3}(?:[-+](?=[ \t]|$)|#{1,6}(?=\s|$))/
const RULE = /^ {0,3}(?:-[ \t]*){3,}$/
// `- --` is a rule too, the bullet's own dash counted.
const RULE_AFTER_BULLET = /^ {0,3}(?:-[ \t]*){2,}$/
// The editor's own list rule also takes roman numerals and one or two letters, as in `No. 5`.
const ORDERED = /^(\s*(?:\d+(?=[.)](?:\s|$))|(?:[ivxlcdm]+|[a-z]{1,2})(?=[.)]\s)))/i
const LETTER = /^\s*[a-z]+[.)]\s/i
// Below a line of text only a list starting at 1 opens, except in a list item, where any does.
const ORDERED_BELOW_TEXT = /^( {0,3}1)[.)](?=[ \t]|\s*$)/
// Below a line of text, a run of `-` or `=` makes that text a heading.
const UNDERLINE = /^ {0,3}(?:-+|=+)$/

/**
 * Where in `line` the backslash goes that keeps it text, or -1 when it opens no block.
 * `trimmed` marks the document's first line, which the save writes without its indent.
 */
function markerIndex(
  line: string,
  belowText: boolean,
  inListItem: boolean,
  trimmed: boolean,
): number {
  const ordered = (belowText && !inListItem ? ORDERED_BELOW_TEXT : ORDERED).exec(line)
  if (ordered) return ordered[1].length
  // The save trims the document end, a non-breaking space included.
  const end = line.trimEnd()
  // Four spaces or a tab make a line code, but not here: a list item reads them as nesting.
  const bare = trimmed || (belowText && inListItem) ? end.trimStart() : end
  const opens =
    BULLET_OR_HEADING.test(bare) ||
    (inListItem ? RULE_AFTER_BULLET : RULE).test(bare) ||
    (belowText && UNDERLINE.test(bare))
  return opens ? line.search(/\S/) : -1
}

/**
 * Puts a backslash sentinel before each block marker that starts a line of a paragraph.
 * `opensDoc` says the document's first text is in this paragraph, `keepLetter` that a letter
 * marker on its first line loads as text.
 */
function escapeBlockMarkers(
  nodes: JSONContent[],
  backslash: string,
  inListItem: boolean,
  opensDoc: boolean,
  keepLetter: boolean,
): JSONContent[] {
  const texts = nodes.map((node) => {
    if (node.type === "hardBreak") return "  \n"
    return node.type === "text" ? (node.text ?? "") : "x"
  })
  const lines = texts.join("").split("\n")
  const inserts = new Set<number>()
  const lineStarts = new Set<number>()
  const firstLine = opensDoc ? lines.findIndex((line) => line.trim() !== "") : -1
  let pos = 0
  lines.forEach((line, i) => {
    const belowText = i > 0 && lines[i - 1].trim() !== ""
    const at = markerIndex(line, belowText, inListItem, i === firstLine)
    lineStarts.add(pos)
    const kept = keepLetter && i === 0 && LETTER.test(line)
    if (at >= 0 && !kept) inserts.add(pos + at)
    pos += line.length + 1
  })
  if (inserts.size === 0) return nodes

  let start = 0
  return nodes.map((node, i) => {
    const from = start
    start += texts[i].length
    if (node.type !== "text" || isCode(node)) return node
    // A mark's delimiter comes first on the line, so what follows it opens no block.
    let atLineStart = lineStarts.has(from) && !node.marks?.length
    let text = ""
    for (let k = 0; k < texts[i].length; k++) {
      if (atLineStart && inserts.has(from + k)) text += backslash
      text += texts[i][k]
      if (texts[i][k] === "\n") atLineStart = true
    }
    return { ...node, text }
  })
}

const isBlank = (node: JSONContent) =>
  node.type === "paragraph" && (node.content ?? []).every((n) => n.text?.trim() === "")

/** `- A. Smith` loads as text, unless a numbered list follows it in the item. */
const startsItemAsText = (item: JSONContent, index: number) =>
  (item.type === "listItem" || item.type === "taskItem") &&
  index === 0 &&
  item.content?.[1]?.type !== "orderedList"

/**
 * `within` holds the types of the nodes around `node`, `opensDoc` and `keepLetter` are as in
 * `escapeBlockMarkers`.
 */
function prepare(
  node: JSONContent,
  sentinels: Sentinels,
  hidden: HiddenRuns,
  within: string[] = [],
  opensDoc = false,
  keepLetter = false,
): JSONContent {
  const inCell = within.includes("tableCell") || within.includes("tableHeader")
  // The serializer's trailing-whitespace pattern is quadratic on a long inner run. A table cell
  // collapses its runs anyway, other code keeps them.
  if (node.type === "text") {
    const text = node.text ?? ""
    return { ...node, text: isCode(node) && !inCell ? hideRuns(text, hidden) : capWhitespace(text) }
  }
  if (!node.content) return node
  if (node.type === "codeBlock") return node
  const inner = [...within, node.type ?? ""]
  // One blank paragraph at the start is trimmed away too, a second one is written as `&nbsp;`.
  const first = node.type !== "doc" ? -1 : isBlank(node.content[0]) ? 1 : 0
  const content = node.content.map((child, i) =>
    prepare(child, sentinels, hidden, inner, i === first, startsItemAsText(node, i)),
  )
  if (!content.some((child) => child.type === "text")) return { ...node, content }
  const inline = escapeOpeners(
    splitCodeAtMarks(dropMarksInsideWords(loosenMarksAtAtoms(content))),
    sentinels,
  )
  if (node.type !== "paragraph" || inCell) return { ...node, content: inline }
  const inListItem = within.includes("listItem") || within.includes("taskItem")
  return {
    ...node,
    content: escapeBlockMarkers(inline, sentinels[BACKSLASH], inListItem, opensDoc, keepLetter),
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
  const unused = () => {
    while (taken.includes(String.fromCharCode(code))) code++
    return String.fromCharCode(code++)
  }
  for (const c of [...Object.keys(ESCAPES), BACKSLASH]) sentinels[c] = unused()
  const hidden: HiddenRuns = { mark: unused(), runs: [] }
  let markdown = serialize(prepare(doc, sentinels, hidden))
  for (const [c, sentinel] of Object.entries(sentinels)) {
    markdown = markdown.replaceAll(sentinel, ESCAPES[c]?.escaped ?? c)
  }
  return restoreRuns(markdown, hidden)
}
