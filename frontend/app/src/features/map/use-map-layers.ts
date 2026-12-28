/**
 * The layer pipeline a map's tab and its Layers drawer share, with instances, load states, the
 * clock, the one selection, resolved layers and rows. Runs inside the map tab's context.
 */
import { useCallback, useEffect, useMemo, useRef } from "react"
import type { Bounds } from "@/components/map"
import { useProjectNetworks } from "@/lib/api/queries"
import type { MapLayerSpec } from "@/lib/api/types"
import { useIsDark } from "@/lib/theme"
import { useScratch, useTabField } from "@/workspace"
import { formatClock, parseClock, type ClockValue } from "./clock/clock"
import type { LayerInstance, LayerState } from "./layers/contract"
import { READY_REFETCH_INTERVAL } from "./layers/chart-query"
import { LAYER_TYPES } from "./layers/registry"
import { layerRows, specInstances } from "./model"
import type { MapSelection } from "./selection/selection"
import { hashKey, layerName, patchLayer, seedHashes } from "./spec"
import { useLayerMap } from "./use-layer-map"
import type { useMapDoc } from "./doc"

type Spec = ReturnType<typeof useMapDoc>["spec"]
type Edit = (fn: (s: NonNullable<Spec>) => NonNullable<Spec>) => void

const PENDING: LayerState<unknown> = { kind: "pending" }
/** The layer type that loads by its network's record version. */
const NETWORK_TYPE = "network"

/** The instance with its params filled with its type's defaults, which a stored spec can omit. */
export function withDefaults(instance: LayerInstance): LayerInstance {
  let type
  try {
    type = LAYER_TYPES.get(instance.type)
  } catch {
    return instance
  }
  const parsed = type.params.safeParse(instance.params)
  return parsed.success ? { ...instance, params: parsed.data } : instance
}

/**
 * `edit` (editors only) saves a layer's params from its controls, a committed clock, and each
 * layer's first ready hash, so a later rewrite shows as changed.
 */
export function useMapLayers(
  spec: Spec,
  projectId: string,
  edit?: Edit,
  viewBounds: Bounds | null = null,
) {
  const isDark = useIsDark()
  const instances = useMemo(() => (spec ? specInstances(spec).map(withDefaults) : []), [spec])
  const titles = useMemo(
    () => Object.fromEntries((spec?.layers ?? []).map((l) => [l.id, layerName(l)])),
    [spec],
  )

  // Network layers wait for the listing, so they never load once without their record version.
  const byVersion = useMemo(() => instances.filter((i) => i.type === NETWORK_TYPE), [instances])
  const hasNetwork = byVersion.length > 0
  const { data: listing, isPending: listingPending } = useProjectNetworks(
    hasNetwork ? projectId : undefined,
    { throwOnError: false, refetchInterval: hasNetwork ? READY_REFETCH_INTERVAL : undefined },
  )
  const networks = useMemo(() => new Map(listing?.data.map((n) => [n.path, n])), [listing])
  const versions = useMemo(() => {
    const out: Record<string, string | null> = {}
    for (const i of byVersion) {
      out[i.source.path] = networks.get(i.source.path)?.version ?? null
    }
    return out
  }, [byVersion, networks])
  const preloaded = useMemo(
    () =>
      hasNetwork && listingPending
        ? Object.fromEntries(byVersion.map((i) => [i.id, PENDING]))
        : undefined,
    [hasNetwork, listingPending, byVersion],
  )

  // The tab's `t` overrides the saved clock, and a committed clock is saved like the camera.
  const [t, setT] = useTabField("t")
  const saved = spec?.clock ?? ""
  const clockValue = useMemo(() => parseClock(t || saved), [t, saved])
  const savedRef = useRef(saved)
  savedRef.current = saved
  const onClock = useCallback(
    (v: ClockValue) => {
      const text = formatClock(v)
      setT(text)
      if (edit && text !== savedRef.current) edit((s) => ({ ...s, clock: text }))
    },
    [setT, edit],
  )

  const [stored, setStored] = useScratch("layers")
  const selectionValue = useMemo<MapSelection>(
    () => ({ active: stored.active || null, keys: stored.keys }),
    [stored.active, stored.keys],
  )
  const onSelection = useCallback(
    (next: MapSelection) => setStored({ active: next.active ?? "", keys: next.keys }),
    [setStored],
  )

  const onParams = useMemo(
    () =>
      edit
        ? (id: string, next: unknown) =>
            edit((s) => patchLayer(s, id, { params: next as MapLayerSpec["params"] }))
        : undefined,
    [edit],
  )

  const map = useLayerMap({
    registry: LAYER_TYPES,
    instances,
    ctx: { projectId, version: undefined },
    versions,
    preloaded,
    clock: { value: clockValue, onValue: onClock },
    selection: { value: selectionValue, onValue: onSelection },
    isDark,
    titles,
    viewBounds,
    onParams,
  })

  const readyHashes = useMemo(
    () =>
      Object.fromEntries(
        instances.flatMap((i) => {
          const st = map.states[i.id]
          return st?.kind === "ready" && st.hash
            ? [[hashKey(i.id, i.source), st.hash] as const]
            : []
        }),
      ),
    [map.states, instances],
  )
  useEffect(() => {
    if (edit && spec && seedHashes(spec, readyHashes) !== spec)
      edit((s) => seedHashes(s, readyHashes))
  }, [edit, spec, readyHashes])

  const rows = useMemo(
    () => (spec ? layerRows(spec, map.layers, map.notes) : []),
    [spec, map.layers, map.notes],
  )
  return { map, rows, states: map.states }
}
