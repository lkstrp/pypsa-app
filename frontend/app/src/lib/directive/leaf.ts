/** The leaf line `::name{...}`, or bare `::name`, alone on its line. */
import { formatAttrs, parseAttrs } from "./attrs"

export const LEAF_LINE = /^::([A-Za-z][\w-]*)(?:\{([^\n]*)\})?[ \t]*(?:\n|$)/

/** The directive at the start of `text` (trailing whitespace allowed), null for anything else. */
export function parseLeafLine(
  text: string,
): { name: string; attrs: Record<string, string>; raw: string } | null {
  const line = text.trim()
  const match = LEAF_LINE.exec(line)
  if (!match || match[0].length !== line.length) return null
  return { name: match[1], attrs: parseAttrs(match[2] ?? ""), raw: line }
}

/** `::name{...}` with every value re-quoted, a bare `::name` without attrs. */
export function formatLeafLine(name: string, attrs: Record<string, string>): string {
  const formatted = formatAttrs(attrs)
  return formatted ? `::${name}{${formatted}}` : `::${name}`
}

// The backend's `parse_leaf_lines` patterns, applied per line.
const CHART_LINE = /^::chart(?:\{[^\n]*\})?[ \t]*\r?$/
/** A backtick fence takes no backtick after it, else the line is inline code. */
const FENCE = /^ {0,3}(`{3,}(?=[^`]*$)|~{3,})([^\n]*)$/

/** Which of `lines` are `::chart` lines, those in code fences aside. */
export function chartLineIndexes(lines: string[]): number[] {
  let open = ""
  return lines.flatMap((line, i) => {
    const [, marker, rest] = FENCE.exec(line) ?? []
    if (open) {
      if (marker?.startsWith(open) && !rest.trim()) open = ""
      return []
    }
    if (marker) open = marker
    return CHART_LINE.test(line) ? [i] : []
  })
}

/** Whether a `::chart` line of `markdown`, code blocks aside, cites `address`. */
export function citesAddress(markdown: string, address: string): boolean {
  const lines = markdown.split("\n")
  return chartLineIndexes(lines).some((i) => parseLeafLine(lines[i])?.attrs.address === address)
}
