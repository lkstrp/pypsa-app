/** Test helper: the stored layer a chart fixture's definition would be placed as. */
import type { ChartDefinition, MapLayerSpec } from "@/lib/api/types"

/** Keeps `params` identity per definition so the built-layer cache hits. */
const paramsOf = new WeakMap<ChartDefinition, MapLayerSpec["params"]>()

export function layerSpecOf(
  id: string,
  definition: ChartDefinition,
  extra: Partial<MapLayerSpec> = {},
): MapLayerSpec {
  const { source, form, query, style, echarts } = definition as unknown as {
    source: "grid" | "geometry" | "capacity_map"
    form: string
    query: unknown
    style?: unknown
    echarts?: unknown
  }
  const path =
    "networks" in definition
      ? (definition.networks[0] ?? "")
      : "files" in definition
        ? (definition.files[0] ?? "")
        : ""
  let params = paramsOf.get(definition)
  if (!params) {
    params = {
      form,
      query,
      ...(style === undefined ? {} : { style }),
      ...(echarts === undefined ? {} : { echarts }),
    } as MapLayerSpec["params"]
    paramsOf.set(definition, params)
  }
  return {
    id,
    type: source,
    source: { kind: source === "capacity_map" ? "network" : "file", path, hash: "h" },
    params,
    visible: true,
    ...extra,
  }
}
