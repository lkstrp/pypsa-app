/** A small markdown renderer for model text that builds React elements, never HTML strings. */
import type { ReactNode } from "react"

const INLINE =
  /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\[[^\]\n]+\]\([^)\s]+\))|(\*[^*\s][^*\n]*\*)/g
const LINK = /^\[([^\]]+)\]\(([^)\s]+)\)$/
const HEADING = /^(#{1,6})\s+(.*)$/
const BULLET = /^\s*[-*+]\s+(.*)$/
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/
const FENCE = /^```/

function isHttpUrl(url: string): boolean {
  return /^https?:\/\/[^\s]+$/i.test(url)
}

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const out: ReactNode[] = []
  let last = 0
  let n = 0
  for (const match of text.matchAll(INLINE)) {
    const token = match[0]
    const start = match.index ?? 0
    if (start > last) out.push(text.slice(last, start))
    const key = `${keyPrefix}-${n++}`
    if (match[1]) {
      out.push(
        <code key={key} className="rounded bg-muted px-1 py-0.5 font-mono text-[0.85em]">
          {token.slice(1, -1)}
        </code>,
      )
    } else if (match[2]) {
      out.push(<strong key={key}>{renderInline(token.slice(2, -2), key)}</strong>)
    } else if (match[3]) {
      const link = LINK.exec(token)
      if (link && isHttpUrl(link[2])) {
        out.push(
          <a
            key={key}
            href={link[2]}
            target="_blank"
            rel="noreferrer noopener"
            className="underline underline-offset-2"
          >
            {link[1]}
          </a>,
        )
      } else {
        out.push(token)
      }
    } else {
      out.push(<em key={key}>{renderInline(token.slice(1, -1), key)}</em>)
    }
    last = start + token.length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

const HEADING_CLASS = ["text-lg", "text-base", "text-sm", "text-sm", "text-sm", "text-sm"]

/** Renders `text` as markdown elements. Empty text renders nothing. */
export function renderMarkdown(text: string): ReactNode {
  const lines = text.replace(/\r\n?/g, "\n").split("\n")
  const blocks: ReactNode[] = []
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    const key = `b${blocks.length}`
    if (line.trim() === "") {
      i++
    } else if (FENCE.test(line.trim())) {
      const body: string[] = []
      i++
      while (i < lines.length && !FENCE.test(lines[i].trim())) body.push(lines[i++])
      i++
      blocks.push(
        <pre key={key} className="overflow-auto rounded-md bg-muted p-2 font-mono text-xs">
          <code>{body.join("\n")}</code>
        </pre>,
      )
    } else if (HEADING.test(line)) {
      const [, hashes, content] = HEADING.exec(line) ?? []
      const level = hashes.length
      const Tag = `h${level}` as "h1"
      blocks.push(
        <Tag key={key} className={`${HEADING_CLASS[level - 1]} font-semibold`}>
          {renderInline(content, key)}
        </Tag>,
      )
      i++
    } else if (BULLET.test(line) || NUMBERED.test(line)) {
      const ordered = NUMBERED.test(line) && !BULLET.test(line)
      const matcher = ordered ? NUMBERED : BULLET
      const items: ReactNode[] = []
      while (i < lines.length && matcher.test(lines[i])) {
        const content = (matcher.exec(lines[i]) ?? [])[1] ?? ""
        items.push(<li key={`${key}-${items.length}`}>{renderInline(content, `${key}-${items.length}`)}</li>)
        i++
      }
      const List = ordered ? "ol" : "ul"
      blocks.push(
        <List key={key} className={`${ordered ? "list-decimal" : "list-disc"} pl-5`}>
          {items}
        </List>,
      )
    } else {
      const para: string[] = []
      while (
        i < lines.length &&
        lines[i].trim() !== "" &&
        !FENCE.test(lines[i].trim()) &&
        !HEADING.test(lines[i]) &&
        !BULLET.test(lines[i]) &&
        !NUMBERED.test(lines[i])
      ) {
        para.push(lines[i++])
      }
      blocks.push(
        <p key={key} className="whitespace-pre-wrap">
          {renderInline(para.join("\n"), key)}
        </p>,
      )
    }
  }
  return <div className="flex flex-col gap-2">{blocks}</div>
}
