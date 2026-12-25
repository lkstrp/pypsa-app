import { tabKey } from "./codec"
import { createContext, useCallback, useContext, useMemo } from "react"
import { useStoredDefaults } from "@/lib/use-stored-defaults"
import type { FieldPatch } from "./codec"
import {
  fieldOf,
  kindOf,
  type DescriptorOf,
  type FieldName,
  type FieldValue,
  type ScratchOf,
  type ScratchSection,
  type TabDescriptor,
  type TabKindId,
} from "./kinds"
import { rendererOf } from "./registry"
import { listTabs } from "./layout/model"
import { activeSlice, descOf, focusedRef, useLayoutStore } from "./layout/store"
import type { ScratchPatch, TabEntry } from "./types"

/**
 * The tab a piece of editor content belongs to. Content components read their
 * per-tab state through this, never the active tab, which may be
 * another group's.
 */
export interface TabContextValue {
  /** The group showing this tab. */
  groupId: string
  /** The surface's descriptor and its view state, keyed by `refKey`. */
  entry: TabEntry
  /** Patch this tab's view fields. They are browser-only and never reach the URL. */
  setFields: (patch: FieldPatch) => void
  /** Merge a patch (an object, or an updater of the current slot) into one scratch slot of this tab. */
  setScratch: (section: ScratchSection, patch: ScratchPatch) => void
  /** In-memory values the tab's content publishes for its inspector, by name. */
  bridge: Readonly<Record<string, unknown>>
  setBridge: (name: string, value: unknown) => void
}

export const TabContext = createContext<TabContextValue | null>(null)

export function useTabEntry(): TabContextValue {
  const ctx = useContext(TabContext)
  if (!ctx) throw new Error("useTabEntry must be used inside an editor group's content")
  return ctx
}

/** A live value shared between a tab's content and its inspector sections, in memory only. */
export function useTabBridge<T>(name: string): [T | undefined, (v: T | undefined) => void] {
  const { bridge, setBridge } = useTabEntry()
  const set = useCallback((v: T | undefined) => setBridge(name, v), [setBridge, name])
  return [bridge[name] as T | undefined, set]
}

/** This tab's descriptor, narrowed to `kind`. Throws when the tab is of another kind. */
export function useDescriptor<K extends TabKindId>(kind: K): DescriptorOf<K> {
  const { desc } = useTabEntry().entry
  if (desc.kind !== kind) throw new Error(`Expected a ${kind} tab, got ${desc.kind}`)
  return desc as DescriptorOf<K>
}

/** The project whose workspace is on screen, undefined outside one. */
export function useProjectId(): string | undefined {
  return useLayoutStore((s) => s.activeProjectId ?? undefined)
}

/**
 * The focused tab's descriptor: the active tab of the group last interacted with.
 * Undefined when nothing is open or the surface cannot be resolved.
 */
export function useFocusedDescriptor(): TabDescriptor | undefined {
  const projectId = useLayoutStore((s) => s.activeProjectId)
  const kind = useLayoutStore((s) => focusedRef(s)?.kind)
  const id = useLayoutStore((s) => focusedRef(s)?.id)
  return useMemo(
    () =>
      projectId && kind !== undefined && id !== undefined
        ? ((rendererOf(kind)?.decodeId(id, projectId) as TabDescriptor | null | undefined) ??
          undefined)
        : undefined,
    [projectId, kind, id],
  )
}

/** The descriptors of every surface on the active project's stage, groups left to right. Placeholders are left out. */
export function useOpenDescriptors(): TabDescriptor[] {
  const projectId = useLayoutStore((s) => s.activeProjectId)
  const layout = useLayoutStore((s) => activeSlice(s)?.history.present)
  return useMemo(
    () =>
      projectId && layout
        ? listTabs(layout).flatMap((t) => {
            const desc = descOf(t.ref, projectId)
            return desc ? [desc] : []
          })
        : [],
    [projectId, layout],
  )
}

/** The tab keys of the surfaces on screen, one per group. */
export function useShownKeys(): ReadonlySet<string> {
  const projectId = useLayoutStore((s) => s.activeProjectId)
  const layout = useLayoutStore((s) => activeSlice(s)?.history.present)
  return useMemo(
    () =>
      new Set(
        layout?.groups.flatMap((g) => {
          const tab = g.tabs[g.active]
          const desc = tab && projectId ? descOf(tab.ref, projectId) : null
          return desc ? [tabKey(desc)] : []
        }),
      ),
    [projectId, layout],
  )
}

/** Patch the focused tab's fields, a non-hook for workspace panels and commands. */
export function setFocusedFields(patch: FieldPatch) {
  const s = useLayoutStore.getState()
  const ref = focusedRef(s)
  if (ref) s.setFields(ref, patch)
}

/**
 * Patch the fields of the tab that owns this subtree, falling back to the
 * focused tab outside one. This is how workspace panels act on whatever the
 * editor is showing.
 */
export function useSetFields(): (patch: FieldPatch) => void {
  return useContext(TabContext)?.setFields ?? setFocusedFields
}

/** One view field of this tab: the stored value or the kind's default, and its setter. */
export function useTabField<N extends FieldName>(
  name: N,
): readonly [FieldValue<N>, (v: FieldValue<N>) => void] {
  const { entry, setFields } = useTabEntry()
  const def = fieldOf(kindOf(entry.desc), name)
  if (!def) throw new Error(`A ${entry.desc.kind} tab declares no field "${name}"`)
  const raw = entry.state.fields[name]
  // Memoized so a list or camera field keeps one identity per stored string.
  const value = useMemo(
    () => ((raw === undefined ? null : def.codec.parse(raw)) ?? def.default) as FieldValue<N>,
    [raw, def],
  )
  const set = useCallback(
    (v: FieldValue<N>) => setFields({ [name]: def.codec.format(v) }),
    [setFields, name, def],
  )
  return [value, set]
}

/** A section's own non-addressable state, typed and initialised from the tab kind's table. */
export function useScratch<S extends ScratchSection>(
  section: S,
): readonly [ScratchOf<S>, (patch: ScratchPatch<ScratchOf<S>>) => void] {
  const { entry, setScratch } = useTabEntry()
  const def = kindOf(entry.desc).sections.find((s) => s.id === section)
  if (!def?.scratch)
    throw new Error(`A ${entry.desc.kind} tab declares no scratch for section "${section}"`)
  const stored = entry.state.scratch[section] as Partial<Record<string, unknown>> | undefined
  const value = useStoredDefaults(
    stored,
    def.scratch.initial as Record<string, unknown>,
  ) as ScratchOf<S>
  const patch = useCallback(
    (next: ScratchPatch<ScratchOf<S>>) => setScratch(section, next as ScratchPatch),
    [setScratch, section],
  )
  return [value, patch]
}
