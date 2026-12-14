import type { ReactNode } from "react"
import { useMemo, useState } from "react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, renderHook } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { MapGeoResponse, MapSnapshotsResponse, MapSourcesResponse } from "@/lib/api/types"
import type { ClockValue } from "./clock/clock"
import type { LayerInstance, LayerState } from "./layers/contract"
import { networkParams, type NetworkParams } from "./layers/network/params"
import { networkType, type NetworkData } from "./layers/network/type"
import { createRegistry } from "./layers/registry-core"
import type { MapSelection } from "./selection/selection"
import { useLayerMap } from "./use-layer-map"

// The values queries need the API, so the test type draws without frames; the clock still reaches build.
const registry = createRegistry([{ ...networkType, frames: undefined } as never])

function geoOf(names: string[]): MapGeoResponse {
  return {
    version: "v1",
    carrier: "AC",
    carriers: [],
    conversions: {},
    dropped: 0,
    units: {},
    locations: {
      name: names,
      bus: names,
      x: names.map((_, i) => i * 10),
      y: names.map(() => 0),
      country: names.map(() => null),
      v_nom: names.map(() => null),
    },
    edges: {
      name: [],
      component: [],
      carrier: [],
      loc0: [],
      loc1: [],
      x0: [],
      y0: [],
      x1: [],
      y1: [],
      length: [],
      geometry: [],
    },
  }
}

const sources: MapSourcesResponse = {
  statistics: {
    bus: [
      {
        kind: "statistic",
        ref: "s:cap",
        name: "cap",
        unit: "MW",
        dtype: "numeric",
        signed: false,
        time_varying: true,
        location: "statistic",
        aggregation: null,
        default: null,
        label: "Capacity",
        description: null,
      },
    ],
    branch: [],
  },
  attributes: {},
}

/** Hourly snapshots on 2030-01-01 from `first` for `count` hours. */
function hourly(first: number, count: number): MapSnapshotsResponse {
  const at = (h: number) => `2030-01-01T${String(h).padStart(2, "0")}:00:00Z`
  const snapshots = Array.from({ length: count }, (_, i) => at(first + i))
  return {
    datetime: true,
    horizon: { count, start: snapshots[0]!, end: at(first + count) },
    offered: ["all", "snapshot"],
    snapshots,
    steps: {},
  }
}

const dataOf = (names: string[], snapshots: MapSnapshotsResponse): NetworkData => ({
  geo: geoOf(names),
  sources,
  snapshots,
  carriers: { colorFor: () => "#112233", nameFor: (c) => c },
  query: { projectId: "p", path: "n.nc", version: null, carrier: "AC" },
})

const inst = (id: string, visible = true): LayerInstance<NetworkParams> => ({
  id,
  type: "network",
  source: { kind: "network", path: `${id}.nc` },
  params: networkParams.parse({ size: "s:cap" }),
  visible,
})

// B's axis runs 00:00-02:00, an hour before A's 01:00-03:00.
const preloaded: Record<string, LayerState<unknown>> = {
  A: { kind: "ready", hash: "h", data: dataOf(["A1", "A2"], hourly(1, 3)) },
  B: { kind: "ready", hash: "h", data: dataOf(["B1", "B2"], hourly(0, 3)) },
}
const A_LAST = Date.parse("2030-01-01T03:00:00Z")

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
)

function mount(props: {
  reg?: typeof registry
  visible?: Record<string, boolean>
  clock?: ClockValue
  sel?: MapSelection
}) {
  return renderHook(
    (p: { visible: Record<string, boolean> }) => {
      const [clock, setClock] = useState<ClockValue>(props.clock ?? { step: "all", at: null })
      const [selection, setSelection] = useState<MapSelection>(
        props.sel ?? { active: null, keys: [] },
      )
      const instances = useMemo(
        () => [inst("A", p.visible.A ?? true), inst("B", p.visible.B ?? true)],
        [p.visible],
      )
      return useLayerMap({
        registry: props.reg ?? registry,
        instances,
        ctx: { projectId: "p", version: undefined },
        clock: { value: clock, onValue: setClock },
        selection: { value: selection, onValue: setSelection },
        isDark: false,
        titles: { A: "Alpha", B: "Beta" },
        preloaded,
      })
    },
    { wrapper, initialProps: { visible: props.visible ?? {} } },
  )
}

describe("useLayerMap", () => {
  it("gives two network layers one group and legend each over a merged axis", () => {
    const { result } = mount({})
    expect(result.current.groups.map((g) => g.id)).toEqual(["A", "B"])
    expect(result.current.layers.map((l) => l.built?.legend?.name)).toEqual([
      "Capacity",
      "Capacity",
    ])
    expect(result.current.merged?.snapshots).toHaveLength(4)
    expect(Object.keys(result.current.clock.times).sort()).toEqual(["A", "B"])
  })

  it("drops a hidden layer from the axis", () => {
    const { result, rerender } = mount({})
    rerender({ visible: { B: false } })
    expect(result.current.merged?.snapshots).toHaveLength(3)
    expect(Object.keys(result.current.clock.times)).toEqual(["A"])
    expect(result.current.groups.map((g) => g.id)).toEqual(["A"])
  })

  it("puts a layer outside the clock on a note naming the time it shows", () => {
    const { result } = mount({ clock: { step: "snapshot", at: A_LAST } })
    expect(result.current.notes.A).toBeUndefined()
    expect(result.current.notes.B).toMatch(/^No data at .+, showing .+/)
    expect(result.current.clock.times.B).toMatchObject({ exact: false })
  })

  it("makes the layer of a picked bus active and drops the other layer's selection", () => {
    const { result } = mount({ sel: { active: "A", keys: ["bus:A1"] } })
    const ring = (id: string) =>
      result.current.layers
        .find((l) => l.instance.id === id)!
        .built!.scene.points.map((p) => p.ring)
    expect(ring("A")).toEqual([true, false])
    act(() =>
      result.current.selection.onPick([{ kind: "point", id: "B1", layer: "B" }], { shift: false }),
    )
    expect(result.current.selection.selection).toEqual({
      active: "B",
      keys: ["bus:B1"],
    })
    expect(ring("A")).toEqual([false, false])
    expect(ring("B")).toEqual([true, false])
    expect(result.current.activeView?.instance.id).toBe("B")
    expect(result.current.activeView?.title).toBe("Beta")
  })

  it("falls back to pan while the active layer's type has no lasso", () => {
    const noLasso = createRegistry([
      { ...networkType, frames: undefined, lasso: undefined } as never,
    ])
    const plain = mount({ reg: noLasso })
    act(() => plain.result.current.selection.setMode("lasso"))
    expect(plain.result.current.canvas.mode).toBe("pan")
    const capable = mount({})
    act(() => capable.result.current.selection.setMode("lasso"))
    expect(capable.result.current.canvas.mode).toBe("lasso")
  })

  it("returns one hover block per layer, titled", () => {
    const { result } = mount({})
    const blocks = result.current.hoverBlocks([
      { kind: "point", id: "B2", layer: "B" },
      { kind: "point", id: "A1", layer: "A" },
    ])
    expect(blocks.map((b) => [b.entryId, b.title, b.hover])).toEqual([
      ["B", "Beta", { kind: "bus", name: "B2", index: 1 }],
      ["A", "Alpha", { kind: "bus", name: "A1", index: 0 }],
    ])
  })

  it("keeps the result's lists stable across a re-render with nothing changed", () => {
    const visible = {}
    const { result, rerender } = mount({ visible })
    const first = result.current
    rerender({ visible })
    expect(result.current.layers).toBe(first.layers)
    expect(result.current.groups).toBe(first.groups)
    expect(result.current.clock.times).toBe(first.clock.times)
  })
})
