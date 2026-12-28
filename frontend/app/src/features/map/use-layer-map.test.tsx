import type { ReactNode } from "react"
import { useMemo, useState } from "react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, renderHook } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { SceneGroup } from "@/components/map"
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

const inst = (id: string, visible = true, path = `${id}.nc`): LayerInstance<NetworkParams> => ({
  id,
  type: "network",
  source: { kind: "network", path },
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

interface HookProps {
  visible: Record<string, boolean>
  states?: Record<string, LayerState<unknown>>
  paths?: Record<string, string>
  projectId?: string
  opacity?: number
  isDark?: boolean
}

function mount(props: {
  reg?: typeof registry
  visible?: Record<string, boolean>
  clock?: ClockValue
  sel?: MapSelection
  states?: Record<string, LayerState<unknown>>
}) {
  return renderHook(
    (p: HookProps) => {
      const [clock, setClock] = useState<ClockValue>(props.clock ?? { step: "all", at: null })
      const [selection, setSelection] = useState<MapSelection>(
        props.sel ?? { active: null, keys: [] },
      )
      const instances = useMemo(
        () => [
          { ...inst("A", p.visible.A ?? true, p.paths?.A), opacity: p.opacity },
          inst("B", p.visible.B ?? true, p.paths?.B),
        ],
        [p.visible, p.paths, p.opacity],
      )
      return useLayerMap({
        registry: props.reg ?? registry,
        instances,
        ctx: { projectId: p.projectId ?? "p", version: undefined },
        clock: { value: clock, onValue: setClock },
        selection: { value: selection, onValue: setSelection },
        isDark: p.isDark ?? false,
        titles: { A: "Alpha", B: "Beta" },
        preloaded: p.states ?? preloaded,
      })
    },
    { wrapper, initialProps: { visible: props.visible ?? {}, states: props.states } as HookProps },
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

  describe("at many layers", () => {
    const data = dataOf(["A1"], hourly(1, 3))
    // One build for every layer, so the pipeline's own passes are what is measured.
    let built: ReturnType<typeof networkType.build> | undefined
    const light = createRegistry([
      {
        ...networkType,
        frames: undefined,
        timeAxis: () => null,
        build: (...args: Parameters<typeof networkType.build>) =>
          (built ??= networkType.build(...args)),
      } as never,
    ])

    function mountMany(count: number, wrap = (layers: LayerInstance[]) => layers) {
      const layers: LayerInstance[] = Array.from(
        { length: count },
        (_, i) => inst(`L${i}`) as never,
      )
      const states = Object.fromEntries(
        layers.map((i): [string, LayerState<unknown>] => [
          i.id,
          { kind: "ready", hash: "h", data },
        ]),
      )
      const clock = { value: { step: "all", at: null } as ClockValue, onValue: () => {} }
      const selection = { value: { active: null, keys: [] } as MapSelection, onValue: () => {} }
      const ctx = { projectId: "p", version: undefined }
      const titles = {}
      const { result, rerender } = renderHook(
        (p: { instances: LayerInstance[]; isDark: boolean }) =>
          useLayerMap({ registry: light, ctx, clock, selection, titles, preloaded: states, ...p }),
        { wrapper, initialProps: { instances: layers, isDark: false } },
      )
      const before = result.current.groups
      return {
        /** Redraws with new instances and a new theme, so no memo of the pipeline holds. */
        redraw: () => rerender({ instances: wrap([...layers]), isDark: true }),
        expectRedrawn: () => {
          expect(result.current.groups).toHaveLength(count)
          expect(result.current.groups[0]).not.toBe(before[0])
        },
      }
    }

    // A search of the groups or the layers for each layer takes several times this budget.
    it("redraws 40,000 layers within budget", () => {
      const { redraw, expectRedrawn } = mountMany(40_000)
      const start = performance.now()
      redraw()
      const took = performance.now() - start
      expectRedrawn()
      expect(took).toBeLessThan(1500)
    })

    // Counted, since a search by identity is too fast to show in the time above.
    it("reads each layer a fixed number of times", () => {
      let reads = 0
      const { redraw, expectRedrawn } = mountMany(
        1000,
        (layers) =>
          new Proxy(layers, {
            get(target, key, receiver) {
              if (typeof key === "string" && /^\d+$/.test(key)) reads++
              return Reflect.get(target, key, receiver)
            },
          }),
      )
      redraw()
      expectRedrawn()
      expect(reads).toBeLessThan(100_000)
    })
  })

  describe("while a layer's data is on its way", () => {
    const visible = {}
    const next = (): LayerState<unknown> => ({
      kind: "ready",
      hash: "h2",
      data: dataOf(["A1", "A2", "A3"], hourly(1, 3)),
    })
    const groupA = (r: { current: { groups: SceneGroup[] } }) =>
      r.current.groups.find((g) => g.id === "A")

    it("keeps the drawn group while the layer is pending, and lets the legend follow", () => {
      const { result, rerender } = mount({ visible })
      const drawn = groupA(result)
      rerender({ visible, states: { ...preloaded, A: { kind: "pending" } } })
      expect(groupA(result)).toBe(drawn)
      expect(result.current.layers.find((l) => l.instance.id === "A")?.built).toBeNull()
    })

    it("keeps the drawn group while frames load, then draws the new data as a content change", () => {
      const { result, rerender } = mount({ visible })
      const drawn = groupA(result)!
      expect(drawn.content).toBeDefined()
      const loading = { ...(next() as object), loading: true } as LayerState<unknown>
      rerender({ visible, states: { ...preloaded, A: loading } })
      expect(groupA(result)).toBe(drawn)
      rerender({ visible, states: { ...preloaded, A: next() } })
      const landed = groupA(result)!
      expect(landed).not.toBe(drawn)
      expect(landed.content).toBeDefined()
      expect(landed.content).not.toBe(drawn.content)
    })

    it.each([
      ["pending", { kind: "pending" } as LayerState<unknown>],
      ["loading", { ...(next() as object), loading: true } as LayerState<unknown>],
    ])("shows selection, opacity and theme changes on the held data while %s", (_name, state) => {
      const { result, rerender } = mount({ visible })
      const drawn = groupA(result)!
      const states = { ...preloaded, A: state }
      rerender({ visible, states })

      rerender({ visible, states, opacity: 0.3 })
      const faded = groupA(result)!
      expect(faded.scene.points[0]!.alpha).not.toBe(drawn.scene.points[0]!.alpha)
      // The two buses of the held network, not the three on their way, and nothing to fade.
      expect(faded.scene.points.map((p) => p.id)).toEqual(["A1", "A2"])
      expect(faded.content).toBe(drawn.content)

      act(() => result.current.selection.setActive("A"))
      act(() => result.current.setKeys(["bus:A1"]))
      const selected = groupA(result)!
      expect(selected.scene.points.map((p) => p.ring)).toEqual([true, false])

      rerender({ visible, states, opacity: 0.3, isDark: true })
      expect(groupA(result)!.scene).not.toEqual(selected.scene)
      expect(groupA(result)!.content).toBe(drawn.content)
    })

    it("draws a layer that never had data on its first paint, with nothing to fade from", () => {
      const first = { ...(next() as object), loading: true } as LayerState<unknown>
      const { result } = mount({ visible, states: { ...preloaded, A: first } })
      expect(groupA(result)).toBeDefined()
      expect(groupA(result)?.content).toBeUndefined()
    })

    it("drops the group at once on an error, a missing source or a hidden layer", () => {
      const { result, rerender } = mount({ visible })
      for (const state of [
        { kind: "state", text: "boom" },
        { kind: "missing", path: "A.nc" },
      ] as LayerState<unknown>[]) {
        rerender({ visible, states: { ...preloaded, A: state } })
        expect(groupA(result)).toBeUndefined()
        rerender({ visible })
        expect(groupA(result)).toBeDefined()
      }
      rerender({ visible: { A: false }, states: { ...preloaded, A: { kind: "pending" } } })
      expect(groupA(result)).toBeUndefined()
    })

    it("never shows another project's network under the same source path", () => {
      const { result, rerender } = mount({ visible })
      const states = { ...preloaded, A: { kind: "pending" } as LayerState<unknown> }
      rerender({ visible, states })
      expect(groupA(result)).toBeDefined()
      rerender({ visible, states, projectId: "q" })
      expect(groupA(result)).toBeUndefined()
    })

    it("never shows the old network for a different source path", () => {
      const { result, rerender } = mount({ visible })
      rerender({
        visible,
        states: { ...preloaded, A: { kind: "pending" } },
        paths: { A: "other.nc" },
      })
      expect(groupA(result)).toBeUndefined()
    })
  })
})
