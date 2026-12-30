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
  MAX_TABS,
  RECENT_CAP,
  normalize,
  refKey,
  type Group,
  type Layout,
  type SurfaceRef,
  type Tab,
} from "./model"
import { dropRetired, isRetired } from "./retired"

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
  return {
    ref: { kind, id },
    pinned: raw.pinned === true,
    byAssistant: raw.byAssistant === true,
  }
}

function parseGroup(raw: unknown): Group | null {
  if (!isRecord(raw) || !Array.isArray(raw.tabs)) return null
  const tabs = raw.tabs.map(parseTab)
  if (tabs.some((t) => t === null)) return null
  if (typeof raw.size !== "number" || !Number.isFinite(raw.size)) return null
  return {
    id: "",
    tabs: tabs as Tab[],
    active: typeof raw.active === "number" && Number.isInteger(raw.active) ? raw.active : 0,
    size: raw.size,
  }
}

/** The first `MAX_TABS` distinct tabs in reading order, leaving later groups empty. */
function capTabs(groups: Group[]): Group[] {
  const seen = new Set<string>()
  return groups.map((g) => ({
    ...g,
    tabs: g.tabs.filter((t) => {
      const key = refKey(t.ref)
      if (seen.has(key) || seen.size >= MAX_TABS) return false
      seen.add(key)
      return true
    }),
  }))
}

/** A stored layout, or the empty one when it is malformed. */
function parseStoredLayout(raw: unknown): Layout {
  if (!isRecord(raw) || !Array.isArray(raw.groups)) return EMPTY_LAYOUT
  const groups = raw.groups.map(parseGroup)
  if (groups.some((g) => g === null)) return EMPTY_LAYOUT
  // `normalize` cannot size more than 100 groups, so tabs are cut first.
  return normalize({ groups: capTabs(groups as Group[]) })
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
      ...(value.inspector === true && { inspector: true as const }),
    }
  }
  return out
}

/** The workspace frame's panel sizes and mobile view, of which only sizes persist. */
export interface FrameState {
  /** Per resizable surface id, its react-resizable-panels layout. Opaque here. */
  sizes: Record<string, unknown>
  /** Whether the desktop chat column is collapsed to nothing. Persisted. */
  chatHidden: boolean
  mobileView: "editor" | "chat"
  /** The most groups the stage holds at this viewport width. Not persisted. */
  maxGroups: 1 | 2 | 3
}

export const DEFAULT_FRAME: FrameState = {
  sizes: {},
  chatHidden: false,
  mobileView: "editor",
  maxGroups: 3,
}

/** The persisted half of a frame. Fields failing their type check fall back to the default. */
export function parseFrame(raw: unknown): Pick<FrameState, "sizes" | "chatHidden"> {
  const p = isRecord(raw) ? raw : {}
  return {
    sizes: isRecord(p.sizes) ? p.sizes : {},
    chatHidden: p.chatHidden === true,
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
  return out.filter((r) => !isRetired(r)).slice(0, RECENT_CAP)
}

export function parseStoredProject(raw: unknown, projectId: string): StoredProject {
  const p = isRecord(raw) ? raw : {}
  return {
    layout: dropRetired(parseStoredLayout(p.layout)).layout,
    viewState: parseViewState(p.viewState, projectId),
    recent: parseRecent(p.recent),
  }
}

export function parseStoredWorkspace(raw: unknown): {
  projects: Record<string, StoredProject>
  frame: Pick<FrameState, "sizes" | "chatHidden">
} {
  const source = isRecord(raw) && isRecord(raw.projects) ? raw.projects : {}
  const projects: Record<string, StoredProject> = {}
  for (const [id, slice] of Object.entries(source)) projects[id] = parseStoredProject(slice, id)
  return { projects, frame: parseFrame(isRecord(raw) ? raw.frame : undefined) }
}
