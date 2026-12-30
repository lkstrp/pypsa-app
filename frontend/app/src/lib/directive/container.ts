/** The container `:::name ... :::`, nesting tracked line by line. */

const CONTAINER_OPEN = /^:::([A-Za-z][\w-]*)(\{[^\n]*\})?[ \t]*\n/
// Markers are whole lines, so stray `:::` junk or a four-colon fence is skipped.
const NESTED_OPEN = /^:::([A-Za-z][\w-]*)(?:\{[^\n]*\})?[ \t]*$/
const CONTAINER_CLOSE = /^:::[ \t]*$/
/** Unindented only, an indented marker may close a fence opened on a list item's own line. */
const FENCE_OPEN = /^(`{3,}(?=[^`]*$)|~{3,})/
const FENCE_CLOSE = /^ {0,3}(`{3,}|~{3,})\s*$/

/** A text whose suffixes are looked up, so that its lines are indexed once. */
export interface SourceScope {
  source: string
}

/**
 * The remaining length at a line start, to the remaining length at the line closing a
 * container whose body starts there, -1 if it stays open.
 */
type CloseIndex = Map<number, number>

const indexes = new WeakMap<SourceScope, CloseIndex>()

function indexCloses(source: string): CloseIndex {
  const lines = source.split("\n")
  const closes = new Array<number>(lines.length + 2).fill(-1)
  // Per fence character, the later closing runs that no nearer run is as long as.
  const closers: Record<string, { line: number; length: number }[]> = { "`": [], "~": [] }
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i]
    const fence = FENCE_OPEN.exec(line)?.[1]
    if (fence) {
      const stack = closers[fence[0]]
      // Lengths fall towards the top, the nearest run of this length is the last one.
      let low = 0
      let high = stack.length
      while (low < high) {
        const mid = (low + high) >> 1
        if (stack[mid].length >= fence.length) low = mid + 1
        else high = mid
      }
      if (low > 0) closes[i] = closes[stack[low - 1].line + 1]
    } else if (CONTAINER_CLOSE.test(line)) {
      closes[i] = i
    } else if (NESTED_OPEN.test(line)) {
      const nested = closes[i + 1]
      closes[i] = nested === -1 ? -1 : closes[nested + 1]
    } else {
      closes[i] = closes[i + 1]
    }

    const run = FENCE_CLOSE.exec(line)?.[1]
    if (run) {
      const stack = closers[run[0]]
      while (stack.length && stack[stack.length - 1].length <= run.length) stack.pop()
      stack.push({ line: i, length: run.length })
    }
  }

  // Lines are numbered above, callers know them by remaining length.
  const index: CloseIndex = new Map()
  const lengths = new Array<number>(lines.length)
  let length = -1
  for (let i = lines.length - 1; i >= 0; i--) {
    length += lines[i].length + 1
    lengths[i] = length
    index.set(length, closes[i] === -1 ? -1 : lengths[closes[i]])
  }
  return index
}

/** The opener at the start of `src` and where its close line starts. */
function matchContainer(src: string, scope: SourceScope) {
  const open = CONTAINER_OPEN.exec(src)
  if (!open) return null
  let index = indexes.get(scope)
  if (!index) {
    index = indexCloses(scope.source)
    indexes.set(scope, index)
  }
  const remaining = index.get(src.length - open[0].length) ?? -1
  return remaining === -1 ? null : { open, closeStart: src.length - remaining }
}

/** Whether a whole container starts `src`, a suffix of `scope.source`. */
export function containerCloses(src: string, scope: SourceScope): boolean {
  return matchContainer(src, scope) !== null
}

/** The `:::name ... :::` construct at the start of `src`, ignoring markers inside fenced code. */
export function findContainer(
  src: string,
  scope: SourceScope = { source: src },
): { name: string; attrsText?: string; raw: string; inner: string } | null {
  const found = matchContainer(src, scope)
  if (!found) return null
  const { open, closeStart } = found
  const newlineIndex = src.indexOf("\n", closeStart)
  const end = newlineIndex === -1 ? src.length : newlineIndex + 1
  const inner = src.slice(open[0].length, closeStart).replace(/\n$/, "")
  return { name: open[1], attrsText: open[2], raw: src.slice(0, end), inner }
}
