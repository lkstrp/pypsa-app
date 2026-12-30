import { rendererOf, renderers } from "../registry"
import {
  MAX_GROUPS,
  MAX_TABS,
  listTabs,
  normalize,
  type Layout,
  type SurfaceRef,
  type Tab,
} from "./model"
import { dropRetired, isRetired } from "./retired"

/** Token table the parse and print core runs against. */
export interface TokenTable {
  /** Kind of a URL token, or undefined for an unknown token. */
  kindOf(token: string): string | undefined
  /** URL token of a kind, or undefined for an unknown kind. */
  tokenOf(kind: string): string | undefined
  /** Whether the kind's renderer can decode the id. */
  resolves(kind: string, id: string): boolean
}

export type DecodeResult =
  | { layout: Layout; unresolved: SurfaceRef[]; retired: boolean }
  | { error: string }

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

function printGroup(tabs: Tab[], active: number, table: TokenTable): string {
  return tabs
    .map((t, i) => {
      const token = table.tokenOf(t.ref.kind) ?? unknownToken(t.ref.kind)
      return `${token}.${escapeId(t.ref.id)}${i === active && i !== 0 ? "*" : ""}`
    })
    .join("~")
}

/** Null for an empty stage. */
export function printLayout(layout: Layout, table: TokenTable): string | null {
  const groups = layout.groups.filter((g) => g.tabs.length > 0)
  if (groups.length === 0) return null
  const even = evenSizes(groups.length)
  const equal = groups.every((g, i) => g.size === even[i])
  const parts = groups.map((g, i) => {
    const body = printGroup(g.tabs, g.active, table)
    return equal || i === groups.length - 1 ? body : `${body}:${g.size}`
  })
  return `#v2/${parts.join(",")}`
}

// Parse

class ParseError extends Error {}

function fail(message: string): never {
  throw new ParseError(message)
}

interface Parsed {
  layout: Layout
  unresolved: SurfaceRef[]
}

/** The longest layout fragment a link may carry. */
const MAX_HASH_LENGTH = 8192

/** One `tok.id` tab, with the registry deciding whether it resolves. */
function parseRef(raw: string, table: TokenTable, unresolved: SurfaceRef[]): SurfaceRef {
  const dot = raw.indexOf(".")
  if (dot < 1 || /[()]/.test(raw)) fail(`Bad tab "${raw}"`)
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
  return ref
}

/** Whole-percent sizes: all given but the last (which may be implied), or even when none are. */
function resolveSizes(given: (number | undefined)[]): number[] {
  const n = given.length
  if (given.every((s) => s === undefined)) return evenSizes(n)
  if (given.slice(0, -1).some((s) => s === undefined)) fail("Missing size")
  const head = given.slice(0, -1) as number[]
  const last = given[n - 1] ?? 100 - head.reduce((a, b) => a + b, 0)
  const sizes = [...head, last]
  if (last < 1 || sizes.reduce((a, b) => a + b, 0) !== 100) fail("Sizes do not add up to 100")
  return sizes
}

function parseSize(raw: string): number {
  if (!/^\d+$/.test(raw)) fail(`Bad size "${raw}"`)
  const size = Number(raw)
  if (size < 1 || size > 99) fail(`Bad size "${raw}"`)
  return size
}

function parseV2(body: string, table: TokenTable): Parsed {
  const unresolved: SurfaceRef[] = []
  const segments = body.split(",")
  if (segments.length > MAX_GROUPS) fail(`More than ${MAX_GROUPS} groups`)
  const sizes: (number | undefined)[] = []
  let count = 0
  const groups = segments.map((seg) => {
    const colon = seg.indexOf(":")
    sizes.push(colon < 0 ? undefined : parseSize(seg.slice(colon + 1)))
    const tabs: Tab[] = []
    let active = -1
    for (let raw of (colon < 0 ? seg : seg.slice(0, colon)).split("~")) {
      if (++count > MAX_TABS) fail(`More than ${MAX_TABS} tabs`)
      if (raw.endsWith("*")) {
        if (active >= 0) fail("More than one active tab")
        active = tabs.length
        raw = raw.slice(0, -1)
      }
      tabs.push({ ref: parseRef(raw, table, unresolved), pinned: false, byAssistant: false })
    }
    return { id: "", tabs, active: Math.max(active, 0), size: 0 }
  })
  const resolved = resolveSizes(sizes)
  groups.forEach((g, i) => (g.size = resolved[i]))
  return { layout: normalize({ groups }), unresolved }
}

export function parseLayout(hash: string, table: TokenTable): DecodeResult {
  if (hash.length > MAX_HASH_LENGTH) return { error: "Layout link too long" }
  const m = /^#?(v\d+)\/(.*)$/s.exec(hash)
  if (!m) return { error: "Not a layout link" }
  if (m[1] !== "v2") return { error: `Unknown version "${m[1]}"` }
  try {
    const parsed = parseV2(m[2], table)
    const { layout, dropped } = dropRetired(parsed.layout)
    const unresolved = parsed.unresolved.filter((ref) => !isRetired(ref))
    return { layout, unresolved, retired: dropped }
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

/** Layout to its `#v2/...` hash, or null for an empty stage or one with more tabs than a link may carry. */
export function encodeLayout(layout: Layout): string | null {
  if (listTabs(layout).length > MAX_TABS) return null
  return printLayout(layout, registryTable(""))
}

/** A `#v2/...` hash to a layout, with ids checked against `projectId`. */
export function decodeLayout(hash: string, projectId: string): DecodeResult {
  return parseLayout(hash, registryTable(projectId))
}
