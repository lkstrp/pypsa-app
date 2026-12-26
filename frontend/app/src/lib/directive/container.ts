/** The container `:::name ... :::`, nesting tracked line by line. */

const CONTAINER_OPEN = /^:::([A-Za-z][\w-]*)(\{[^\n]*\})?[ \t]*\n/
// Markers are whole lines, so stray `:::` junk or a four-colon fence is skipped.
const NESTED_OPEN = /^:::([A-Za-z][\w-]*)(?:\{[^\n]*\})?[ \t]*$/
const CONTAINER_CLOSE = /^:::[ \t]*$/
/** Unindented only, an indented marker may close a fence opened on a list item's own line. */
const FENCE_OPEN = /^(`{3,}(?=[^`]*$)|~{3,})/
const FENCE_CLOSE = /^ {0,3}(`{3,}|~{3,})\s*$/

/** The `:::name ... :::` construct at the start of `src`, ignoring markers inside fenced code. */
export function findContainer(
  src: string,
): { name: string; attrsText?: string; raw: string; inner: string } | null {
  const open = CONTAINER_OPEN.exec(src)
  if (!open) return null
  const name = open[1]
  const attrsText = open[2]
  const bodyStart = open[0].length

  let depth = 1
  let openFence = ""
  let pos = bodyStart

  while (pos <= src.length) {
    const newlineIndex = src.indexOf("\n", pos)
    const lineEnd = newlineIndex === -1 ? src.length : newlineIndex
    const line = src.slice(pos, lineEnd)

    const fence = FENCE_OPEN.exec(line)?.[1]
    if (openFence) {
      if (FENCE_CLOSE.exec(line)?.[1].startsWith(openFence)) openFence = ""
    } else if (fence) {
      openFence = fence
    } else if (CONTAINER_CLOSE.test(line)) {
      depth -= 1
      if (depth === 0) {
        const inner = src.slice(bodyStart, pos).replace(/\n$/, "")
        let end = lineEnd
        if (src[end] === "\n") end += 1
        return { name, attrsText, raw: src.slice(0, end), inner }
      }
    } else if (NESTED_OPEN.test(line)) {
      depth += 1
    }

    if (newlineIndex === -1) break
    pos = newlineIndex + 1
  }
  return null
}
