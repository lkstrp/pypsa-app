import { rendererOf, renderers } from "../registry"
import {
  MAX_PANES,
  normalize,
  reid,
  type Dir,
  type Layout,
  type Node,
  type Pane,
  type SurfaceRef,
} from "./model"

/** Token table the parse and print core runs against. */
export interface TokenTable {
  /** Kind of a URL token, or undefined for an unknown token. */
  kindOf(token: string): string | undefined
  /** URL token of a kind, or undefined for an unknown kind. */
  tokenOf(kind: string): string | undefined
  /** Whether the kind's renderer can decode the id. */
  resolves(kind: string, id: string): boolean
}

export type DecodeResult = { layout: Layout; unresolved: SurfaceRef[] } | { error: string }

const RESERVED = /[%~,()*:]/g

const escapeId = (id: string): string =>
  id.replace(RESERVED, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase().padStart(2, "0")}`)

/** Even whole-percent split of 100 over n children, the remainder going to the first ones. */
function evenSizes(n: number): number[] {
  const base = Math.floor(100 / n)
  const extra = 100 - base * n
  return Array.from({ length: n }, (_, i) => base + (i < extra ? 1 : 0))
}

/**
 * Kind given to an unknown token that equals a registered kind id (`network` where the token is
 * `net`), so the ref stays unknown instead of rendering as that kind. Printing strips the mark.
 */
const UNKNOWN_MARK = "?"

const unknownToken = (kind: string): string =>
  kind.startsWith(UNKNOWN_MARK) ? kind.slice(UNKNOWN_MARK.length) : kind

// Print

function printNode(node: Node, table: TokenTable): string {
  if (node.type === "pane") {
    return node.tabs
      .map((t, i) => {
        const token = table.tokenOf(t.ref.kind) ?? unknownToken(t.ref.kind)
        return `${token}.${escapeId(t.ref.id)}${i === node.active && i !== 0 ? "*" : ""}`
      })
      .join("~")
  }
  const sizes = node.children.map((c) => c.size)
  const even = evenSizes(sizes.length)
  const equal = sizes.every((s, i) => s === even[i])
  const parts = node.children.map((c, i) => {
    const body = printNode(c.node, table)
    if (equal || i === sizes.length - 1) return body
    return c.node.type === "pane" ? `${body}:${c.size}` : `${body}${c.size}`
  })
  return `${node.dir}(${parts.join(",")})`
}

/** Null for an empty stage, whose root is null or an empty pane. */
export function printLayout(layout: Layout, table: TokenTable): string | null {
  const { root } = layout
  if (!root || (root.type === "pane" && root.tabs.length === 0)) return null
  return `#v1/${printNode(root, table)}`
}

// Parse

class ParseError extends Error {}

function fail(message: string): never {
  throw new ParseError(message)
}

function parseV1(body: string, table: TokenTable): { layout: Layout; unresolved: SurfaceRef[] } {
  let pos = 0
  const unresolved: SurfaceRef[] = []

  const readSize = (): number => {
    const start = pos
    while (pos < body.length && body[pos] >= "0" && body[pos] <= "9") pos++
    if (pos === start) fail(`Bad size at ${pos}`)
    const size = Number(body.slice(start, pos))
    if (size < 1 || size > 99) fail(`Bad size "${body.slice(start, pos)}"`)
    return size
  }

  const readTab = (): { ref: SurfaceRef; active: boolean } => {
    const start = pos
    while (pos < body.length && !"~,()*:".includes(body[pos])) pos++
    if (body[pos] === "(") fail(`Unexpected "(" at ${pos}`)
    const raw = body.slice(start, pos)
    const dot = raw.indexOf(".")
    if (dot < 1) fail(`Bad tab "${raw}"`)
    const token = raw.slice(0, dot)
    let id: string
    try {
      id = decodeURIComponent(raw.slice(dot + 1))
    } catch {
      return fail(`Bad escape in "${raw}"`)
    }
    const kind = table.kindOf(token)
    const unknownKind = table.tokenOf(token) === undefined ? token : `${UNKNOWN_MARK}${token}`
    const ref = { kind: kind ?? unknownKind, id }
    if (kind === undefined || !table.resolves(kind, id)) unresolved.push(ref)
    let active = false
    if (body[pos] === "*") {
      active = true
      pos++
    }
    return { ref, active }
  }

  const readPane = (): Pane => {
    const tabs: Pane["tabs"] = []
    let active = -1
    for (;;) {
      const t = readTab()
      if (t.active) {
        if (active >= 0) fail("More than one active tab")
        active = tabs.length
      }
      tabs.push({ ref: t.ref, pinned: false, byAssistant: false })
      if (body[pos] !== "~") break
      pos++
    }
    return { type: "pane", id: "", tabs, active: Math.max(active, 0) }
  }

  const readNode = (depth = 0): { node: Node; size?: number } => {
    const c = body[pos]
    if ((c === "h" || c === "v") && body[pos + 1] === "(") {
      // A layout of MAX_PANES panes never nests this deep; the cap keeps recursion bounded.
      if (depth >= 2 * MAX_PANES) fail("Splits nested too deep")
      pos += 2
      const kids: { node: Node; size?: number }[] = []
      for (;;) {
        kids.push(readNode(depth + 1))
        if (body[pos] === ",") {
          pos++
          continue
        }
        if (body[pos] === ")") {
          pos++
          break
        }
        if (pos >= body.length) break // truncated closing brackets
        fail(`Unexpected "${body[pos]}" at ${pos}`)
      }
      const node: Node = {
        type: "split",
        id: "",
        dir: c as Dir,
        children: kids.map((k) => ({ node: k.node, size: 0 })),
      }
      assignSizes(
        node,
        kids.map((k) => k.size),
      )
      const size = body[pos] >= "0" && body[pos] <= "9" ? readSize() : undefined
      return { node, size }
    }
    const node = readPane()
    const size = body[pos] === ":" ? (pos++, readSize()) : undefined
    return { node, size }
  }

  const root = readNode()
  if (pos < body.length) fail(`Unexpected "${body[pos]}" at ${pos}`)
  if (root.size !== undefined) fail("A size needs a split to sit in")
  const layout = reid(normalize({ root: root.node }))
  if (!layout.root) fail("Empty layout")
  if (countPanes(layout.root) > MAX_PANES) fail(`More than ${MAX_PANES} panes`)
  return { layout, unresolved }
}

function assignSizes(split: Node, given: (number | undefined)[]): void {
  if (split.type !== "split") return
  const n = given.length
  const set = (sizes: number[]) => split.children.forEach((c, i) => (c.size = sizes[i]))
  if (given.every((s) => s === undefined)) return set(evenSizes(n))
  if (given.slice(0, -1).some((s) => s === undefined)) fail("Missing size")
  const head = given.slice(0, -1) as number[]
  const last = given[n - 1] ?? 100 - head.reduce((a, b) => a + b, 0)
  const sizes = [...head, last]
  if (last < 1 || sizes.reduce((a, b) => a + b, 0) !== 100) fail("Sizes do not add up to 100")
  set(sizes)
}

function countPanes(node: Node): number {
  return node.type === "pane" ? 1 : node.children.reduce((n, c) => n + countPanes(c.node), 0)
}

type Migrator = (body: string, table: TokenTable) => { layout: Layout; unresolved: SurfaceRef[] }

/** One parser per version prefix. */
export const MIGRATORS: Record<string, Migrator> = { v1: parseV1 }

export function parseLayout(hash: string, table: TokenTable): DecodeResult {
  const m = /^#?(v\d+)\/(.*)$/s.exec(hash)
  if (!m) return { error: "Not a layout link" }
  const migrate = Object.hasOwn(MIGRATORS, m[1]) ? MIGRATORS[m[1]] : undefined
  if (!migrate) return { error: `Unknown version "${m[1]}"` }
  try {
    return migrate(m[2], table)
  } catch (e) {
    if (e instanceof ParseError) return { error: e.message }
    throw e
  }
}

// Registry binding

function registryTable(projectId: string): TokenTable {
  return {
    kindOf: (token) => renderers().find((r) => r.token === token)?.id,
    tokenOf: (kind) => rendererOf(kind)?.token,
    resolves: (kind, id) => rendererOf(kind)?.decodeId(id, projectId) != null,
  }
}

/** Layout to its `#v1/...` hash, or null for an empty stage. */
export function encodeLayout(layout: Layout): string | null {
  return printLayout(layout, registryTable(""))
}

/** A `#v1/...` hash to a layout. `projectId` is what the renderers' `decodeId` checks ids against. */
export function decodeLayout(hash: string, projectId: string): DecodeResult {
  return parseLayout(hash, registryTable(projectId))
}
