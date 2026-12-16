import { isRecord } from "@/lib/persisted"
import { normalizeField } from "../codec"
import {
  allFields,
  kindOf,
  type FieldName,
  type ScratchSection,
  type TabDescriptor,
} from "../kinds"
import { rendererOf } from "../registry"
import type { TabState } from "../types"
import {
  EMPTY_LAYOUT,
  MAX_PANES,
  RECENT_CAP,
  listPanes,
  normalize,
  type Layout,
  type Node,
  type SurfaceRef,
  type Tab,
} from "./model"

/** What one project keeps in the browser: the layout with its tab flags, and the per-surface view state. */
export interface StoredProject {
  layout: Layout
  viewState: Record<string, TabState>
  /** Recently opened surfaces, newest first. */
  recent: SurfaceRef[]
}

const isString = (v: unknown): v is string => typeof v === "string" && v !== ""

function parseTab(raw: unknown): Tab | null {
  if (!isRecord(raw) || !isRecord(raw.ref)) return null
  const { kind, id } = raw.ref
  if (!isString(kind) || typeof id !== "string") return null
  return { ref: { kind, id }, pinned: raw.pinned === true, byAssistant: raw.byAssistant === true }
}

function parseNode(raw: unknown): Node | null {
  if (!isRecord(raw) || !isString(raw.id)) return null
  if (raw.type === "pane") {
    if (!Array.isArray(raw.tabs)) return null
    const tabs = raw.tabs.map(parseTab)
    if (tabs.some((t) => t === null)) return null
    const active = typeof raw.active === "number" && Number.isInteger(raw.active) ? raw.active : 0
    return { type: "pane", id: raw.id, tabs: tabs as Tab[], active }
  }
  if (raw.type === "split" && (raw.dir === "h" || raw.dir === "v") && Array.isArray(raw.children)) {
    const children: { node: Node; size: number }[] = []
    for (const c of raw.children) {
      const node = isRecord(c) ? parseNode(c.node) : null
      if (!node || !isRecord(c) || typeof c.size !== "number" || !Number.isFinite(c.size))
        return null
      children.push({ node, size: c.size })
    }
    return { type: "split", id: raw.id, dir: raw.dir, children }
  }
  return null
}

/** A stored layout, or the empty one when it is malformed or holds more than four panes. */
export function parseStoredLayout(raw: unknown): Layout {
  const node = isRecord(raw) ? parseNode(raw.root) : null
  if (!node) return EMPTY_LAYOUT
  const layout = normalize({ root: node })
  return listPanes(layout).length > MAX_PANES ? EMPTY_LAYOUT : layout
}

/** Declared fields only, string values through `normalizeField`, so defaults and empties fall out. */
function parseFields(desc: TabDescriptor, raw: unknown): TabState["fields"] {
  const kind = kindOf(desc)
  const fields: TabState["fields"] = {}
  if (!isRecord(raw)) return fields
  for (const { name } of allFields(kind)) {
    const value = raw[name]
    if (typeof value !== "string") continue
    const stored = normalizeField(kind, name as FieldName, value)
    if (stored !== undefined) fields[name as FieldName] = stored
  }
  return fields
}

function parseScratch(desc: TabDescriptor, raw: unknown): TabState["scratch"] {
  const scratch: TabState["scratch"] = {}
  if (!isRecord(raw)) return scratch
  for (const { id, scratch: def } of kindOf(desc).sections) {
    if (!def || !Object.hasOwn(raw, id)) continue
    const parsed = def.parse(raw[id])
    if (parsed !== null) scratch[id as ScratchSection] = parsed
  }
  return scratch
}

/** View state by surface key. Surfaces the registry cannot decode for this project are dropped. */
function parseViewState(raw: unknown, projectId: string): Record<string, TabState> {
  const out: Record<string, TabState> = {}
  if (!isRecord(raw)) return out
  for (const [key, value] of Object.entries(raw)) {
    const at = key.indexOf(":")
    const desc =
      at > 0 ? rendererOf(key.slice(0, at))?.decodeId(key.slice(at + 1), projectId) : null
    if (!desc || !isRecord(value)) continue
    out[key] = {
      fields: parseFields(desc as TabDescriptor, value.fields),
      scratch: parseScratch(desc as TabDescriptor, value.scratch),
    }
  }
  return out
}

/**
 * The workspace frame around the stage: whether the chat column is open, how
 * wide each resizable surface sits, and which pane shows on mobile. `mobileView`
 * is not persisted, so a reload lands on the editor.
 */
export interface FrameState {
  chat: boolean
  /** Per resizable surface id, its react-resizable-panels layout. Opaque here. */
  sizes: Record<string, unknown>
  mobileView: "editor" | "chat"
}

export const DEFAULT_FRAME: FrameState = { chat: true, sizes: {}, mobileView: "editor" }

/** The persisted half of a frame. Fields failing their type check fall back to the default. */
export function parseFrame(raw: unknown): Pick<FrameState, "chat" | "sizes"> {
  const p = isRecord(raw) ? raw : {}
  return {
    chat: typeof p.chat === "boolean" ? p.chat : DEFAULT_FRAME.chat,
    sizes: isRecord(p.sizes) ? p.sizes : {},
  }
}

function parseRecent(raw: unknown): SurfaceRef[] {
  if (!Array.isArray(raw)) return []
  const out: SurfaceRef[] = []
  for (const r of raw) {
    if (isRecord(r) && isString(r.kind) && typeof r.id === "string") {
      out.push({ kind: r.kind, id: r.id })
    }
  }
  return out.slice(0, RECENT_CAP)
}

export function parseStoredProject(raw: unknown, projectId: string): StoredProject {
  const p = isRecord(raw) ? raw : {}
  return {
    layout: parseStoredLayout(p.layout),
    viewState: parseViewState(p.viewState, projectId),
    recent: parseRecent(p.recent),
  }
}

export function parseStoredWorkspace(raw: unknown): {
  projects: Record<string, StoredProject>
  frame: Pick<FrameState, "chat" | "sizes">
} {
  const source = isRecord(raw) && isRecord(raw.projects) ? raw.projects : {}
  const projects: Record<string, StoredProject> = {}
  for (const [id, slice] of Object.entries(source)) projects[id] = parseStoredProject(slice, id)
  return { projects, frame: parseFrame(isRecord(raw) ? raw.frame : undefined) }
}
