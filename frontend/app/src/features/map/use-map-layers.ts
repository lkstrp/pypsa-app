/** The layer pipeline a map's tab and its sidebar view share: instances, load states, resolved layers, rows. */
import { useEffect, useMemo } from "react"
import { useIsDark } from "@/lib/theme"
import { LAYER_TYPES } from "./layers/registry"
import { resolveLayers } from "./layers/resolve"
import { useLayerStates } from "./layers/use-layer-states"
import { layerRows, specInstances } from "./model"
import { seedHashes } from "./spec"
import type { useMapDoc } from "./doc"

const NO_SELECTION: ReadonlySet<string> = new Set()

type Spec = ReturnType<typeof useMapDoc>["spec"]

/** `seed` (editors only) saves each layer's first ready hash, so a later rewrite shows as changed. */
export function useMapLayers(
  spec: Spec,
  projectId: string,
  seed?: (fn: (s: NonNullable<Spec>) => NonNullable<Spec>) => void,
) {
  const isDark = useIsDark()
  const instances = useMemo(() => (spec ? specInstances(spec) : []), [spec])
  const states = useLayerStates(LAYER_TYPES, instances, { projectId })
  const readyHashes = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(states).flatMap(([id, st]) =>
          st.kind === "ready" ? [[id, st.hash] as const] : [],
        ),
      ),
    [states],
  )
  useEffect(() => {
    if (seed && spec && seedHashes(spec, readyHashes) !== spec)
      seed((s) => seedHashes(s, readyHashes))
  }, [seed, spec, readyHashes])
  const resolved = useMemo(
    () =>
      resolveLayers(LAYER_TYPES, instances, states, {
        isDark,
        time: null,
        selection: NO_SELECTION,
        interaction: "pan",
      }),
    [instances, states, isDark],
  )
  const rows = useMemo(
    () => (spec ? layerRows(spec, resolved.layers) : []),
    [spec, resolved.layers],
  )
  return { states, ...resolved, rows }
}
