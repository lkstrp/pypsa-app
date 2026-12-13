import { describe, expect, it } from "vitest"
import type { MapGeoResponse, MapSnapshotsResponse, MapSourcesResponse } from "@/lib/api/types"
import type { SourceEntry } from "@/lib/api/types"
import { ApiError } from "@/lib/api/errors"
import type { LayerInstance, LayerLoad, LayerState } from "../contract"
import { LAYER_TYPES } from "../registry"
import { resolveLayers, routeHover } from "../resolve"
import { encodingOf } from "./encoding"
import { networkParams, type NetworkParams } from "./params"
import { networkType, type NetworkData } from "./type"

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
      name: ["L1"],
      component: ["Line"],
      carrier: [null],
      loc0: [names[0]!],
      loc1: [names[1]!],
      x0: [0],
      y0: [0],
      x1: [10],
      y1: [0],
      length: [10],
      geometry: [null],
    },
  }
}

function entry(name: string, label: string, timeVarying: boolean): SourceEntry {
  return {
    kind: "statistic",
    ref: `s:${name}`,
    name,
    unit: "MW",
    dtype: "numeric",
    signed: false,
    time_varying: timeVarying,
    location: "statistic",
    aggregation: null,
    default: null,
    label,
    description: null,
  }
}

function sourcesOf(label: string, timeVarying: boolean): MapSourcesResponse {
  return {
    statistics: { bus: [entry("optimal_capacity", label, timeVarying)], branch: [] },
    attributes: {},
  }
}

const snapshots: MapSnapshotsResponse = {
  datetime: false,
  horizon: { count: 3, start: "0", end: "3" },
  offered: ["all", "snapshot"],
  snapshots: ["0", "1", "2"],
  steps: {},
}

function dataOf(names: string[], label: string, timeVarying = false): NetworkData {
  return {
    geo: geoOf(names),
    sources: sourcesOf(label, timeVarying),
    snapshots,
    carriers: { colorFor: () => "#112233", nameFor: (c) => c },
    query: { projectId: "p", path: "n.nc", version: null, carrier: "AC" },
  }
}

const inst = (id: string, path: string): LayerInstance<NetworkParams> => ({
  id,
  type: "network",
  source: { kind: "network", path },
  params: networkParams.parse({}),
  visible: true,
})
const ready = (data: NetworkData): LayerState<unknown> => ({ kind: "ready", hash: "v1", data })
const ctx = {
  isDark: false,
  times: {},
  selection: [] as readonly string[],
  viewBounds: null,
  interaction: "pan" as const,
}

describe("network layer type", () => {
  it("is registered and parses an instance, rejecting an unknown param key", () => {
    const raw = { ...inst("a", "n.nc"), params: {} }
    expect(LAYER_TYPES.parse(raw).type).toBe("network")
    expect(() => LAYER_TYPES.parse({ ...raw, params: { bogus: 1 } })).toThrow()
  })

  it("locates a bus: id at its position and anything else as null", () => {
    const data = dataOf(["A1", "A2"], "Supply")
    expect(networkType.locate?.(data, "bus:A2")).toEqual([10, 0])
    expect(networkType.locate?.(data, "bus:nope")).toBeNull()
    expect(networkType.locate?.(data, "branch:Line:l1")).toBeNull()
  })

  it("defaults to the old field defaults", () => {
    expect(LAYER_TYPES.defaults("network")).toEqual({
      carrier: "",
      size: "",
      busColor: "",
      width: "",
      branchColor: "",
      busCmap: "",
      branchCmap: "",
      flow: true,
      pie: true,
      split: false,
      scale: 1,
      hiddenLayers: [],
      hiddenCarriers: [],
      geometry: false,
    })
  })

  it("resolves two instances over different sources to disjoint primitives and independent legends", () => {
    const { layers, groups } = resolveLayers(
      LAYER_TYPES,
      [inst("one", "a.nc"), inst("two", "b.nc")],
      {
        one: ready(dataOf(["A1", "A2"], "Supply")),
        two: ready(dataOf(["B1", "B2"], "Dispatch")),
      },
      ctx,
    )
    expect(groups.map((g) => g.id)).toEqual(["one", "two"])
    const ids = groups.map((g) => g.scene.points.map((p) => p.id))
    expect(ids).toEqual([
      ["A1", "A2"],
      ["B1", "B2"],
    ])
    expect(layers.map((l) => l.built?.legend?.name)).toEqual(["Supply", "Dispatch"])
  })

  it("routes a pick to the owning instance as a bus target", () => {
    const { layers } = resolveLayers(
      LAYER_TYPES,
      [inst("one", "a.nc"), inst("two", "b.nc")],
      { one: ready(dataOf(["A1", "A2"], "Supply")), two: ready(dataOf(["B1", "B2"], "Dispatch")) },
      ctx,
    )
    const out = routeHover(layers, [{ kind: "point", id: "B2", layer: "two" }])
    expect(out).toEqual([{ id: "two", hover: { kind: "bus", name: "B2", index: 1 } }])
  })

  it("has no time axis for static channels and the snapshot axis for a time-varying one", () => {
    const params = networkParams.parse({})
    expect(networkType.timeAxis!(dataOf(["A", "B"], "Supply", false), params)).toBeNull()
    expect(networkType.timeAxis!(dataOf(["A", "B"], "Supply", true), params)).toMatchObject({
      datetime: false,
    })
  })

  it("selects with bus and branch keys", () => {
    const data = dataOf(["A", "B"], "Supply")
    const select = networkType.select!
    expect(select(data, { kind: "point", id: "A" }, [], false)).toEqual(["bus:A"])
    expect(select(data, { kind: "point", id: "B" }, ["bus:A"], true)).toEqual(["bus:A", "bus:B"])
    expect(select(data, { kind: "point", id: "A" }, ["bus:A"], true)).toEqual([])
    expect(select(data, { kind: "line", id: "Line:L1" }, ["bus:A"], false)).toEqual([
      "branch:Line:L1",
    ])
    expect(select(data, { kind: "point", id: "nope" }, ["bus:A"], false)).toEqual(["bus:A"])
  })

  it("lassos buses and searches locations", () => {
    const data = dataOf(["Alpha", "Beta"], "Supply")
    expect(
      networkType.lasso!(data, [
        { kind: "point", id: "Beta" },
        { kind: "line", id: "Line:L1" },
      ]),
    ).toEqual(["bus:Beta"])
    expect(networkType.search!(data, "alp")).toEqual([{ id: "bus:Alpha", label: "Alpha" }])
  })

  it("derives the encoding from params and sources", () => {
    const enc = encodingOf(
      { ...networkParams.parse({}), pie: false, scale: 2 },
      sourcesOf("S", true),
    )
    expect(enc.resolutions.size.state).toBe("active")
    expect(enc.grouped).toBe(false)
    expect(enc.mono).toBe(true)
    expect(enc.scale).toBe(2)
    expect(enc.timeVarying).toBe(true)
  })

  it("asks one values query per active channel and draws the frame it gets", () => {
    const data = dataOf(["A", "B"], "Supply")
    const params = networkParams.parse({})
    const queries = networkType.frames!(data, params, { time: null })
    expect(queries).toHaveLength(5)
    expect(queries.map((q) => q.enabled !== false)).toEqual([true, false, false, false, false])
    const values = {
      carrier: ["wind", "wind"],
      component: null,
      members: ["A", "B"],
      signed: false,
      steps: null,
      time_varying: false,
      unit: "MW",
      values: [[5, 1]],
    }
    const base = { isDark: false, time: null, selection: [], viewBounds: null }
    const empty = networkType.build(data, params, { ...base, frames: [] })
    const drawn = networkType.build(data, params, { ...base, frames: [values] })
    const radius = (b: typeof drawn) => b.scene.points.map((p) => p.radiusPx)
    expect(radius(drawn)[0]).toBeGreaterThan(radius(empty)[0]!)
    expect(drawn.legend?.name).toBe("Supply")
  })

  it("keeps each channel in its own slot and binding as channels switch on", () => {
    const data = dataOf(["A", "B"], "Supply")
    data.sources = {
      statistics: {
        bus: [entry("optimal_capacity", "Cap", false), entry("other", "Other", false)],
        branch: [entry("optimal_capacity", "Cap", false)],
      },
      attributes: {},
    }
    const before = networkType.frames!(data, networkParams.parse({}), { time: null })
    const after = networkType.frames!(data, networkParams.parse({ busColor: "s:other" }), {
      time: null,
    })
    expect(before.map((q) => q.enabled !== false)).toEqual([true, false, true, false, false])
    expect(after.map((q) => q.enabled !== false)).toEqual([true, true, true, false, false])
    expect(after[2]!.binding).toBe(before[2]!.binding)
    expect(after[1]!.binding).not.toBe(after[2]!.binding)
    expect(before[1]!.binding).toBeUndefined()
    // width's payload in slot 2 never reaches the bus colour table
    const branch = {
      carrier: [],
      component: ["Line"],
      members: ["L1"],
      signed: false,
      steps: null,
      time_varying: false,
      unit: "MW",
      values: [[9]],
    }
    const base = { isDark: false, time: null, selection: [], viewBounds: null }
    const params = networkParams.parse({ busColor: "s:other" })
    const drawn = networkType.build(data, params, {
      ...base,
      frames: [undefined, undefined, branch],
    })
    const none = networkType.build(data, params, { ...base, frames: [] })
    expect(drawn.legend?.scale?.kind).toBe(none.legend?.scale?.kind)
  })

  it("colours a carrier-less component as the old host did, not as the unknown carrier", async () => {
    const answers = [
      geoOf([]),
      sourcesOf("x", false),
      snapshots,
      {},
      { columns: [], index: [], data: [] },
    ]
    let i = 0
    const client = { fetchQuery: async () => answers[i++] }
    const query = networkType.load({ kind: "network", path: "n.nc" }, networkParams.parse({}), {
      projectId: "p",
      version: null,
    } as never)
    const load = (await (query.queryFn as (a: unknown) => Promise<LayerLoad<NetworkData>>)({
      client,
    })) as Extract<LayerLoad<NetworkData>, { state: "ready" }>
    const { data } = load
    expect(data.carriers.colorFor("", false)).not.toBe(data.carriers.colorFor("unknown", false))
  })

  it("answers missing when the geometry read is a 404 and the listing has no version, and hashes by the record version", async () => {
    const geo = { carrier: "AC", carriers: ["AC"], locations: { name: [], x: [], y: [] } }
    const load = (
      fetchQuery: (q: { queryKey: readonly unknown[] }) => Promise<unknown>,
      version: string | null = "v7",
    ) =>
      (
        networkType.load({ kind: "network", path: "n.nc" } as never, { carrier: "" } as never, {
          projectId: "p",
          version: version ?? undefined,
        }) as unknown as {
          queryFn: (c: { client: { fetchQuery: typeof fetchQuery } }) => Promise<unknown>
        }
      ).queryFn({ client: { fetchQuery } })
    await expect(
      load(async (q) => {
        if (JSON.stringify(q.queryKey).includes("geo")) throw new ApiError(404, "gone")
        return {}
      }, null),
    ).resolves.toEqual({ state: "missing", path: "n.nc" })
    // A listed network 404s on an unknown carrier, shown inline.
    await expect(
      load(async (q) => {
        if (JSON.stringify(q.queryKey).includes("geo")) throw new ApiError(404, "no such carrier")
        return {}
      }),
    ).rejects.toMatchObject({ status: 404 })
    await expect(
      load(async (q) => {
        if (JSON.stringify(q.queryKey).includes("geo")) return geo
        throw new Error("only the geometry answers")
      }),
    ).resolves.toMatchObject({ state: "ready", hash: "v7" })
  })

  it("still loads the geometry when only the carrier metadata read fails", async () => {
    const geo = { carrier: "AC", carriers: ["AC"], locations: { name: [], x: [], y: [] } }
    const client = {
      fetchQuery: async (q: { queryKey: readonly unknown[] }) => {
        if (q.queryKey.includes("Carrier")) throw new Error("carrier table 500")
        if (JSON.stringify(q.queryKey).includes("geo")) return geo
        return {}
      },
    }
    const opts = networkType.load(
      { kind: "network", path: "n.nc" } as never,
      { carrier: "" } as never,
      { projectId: "p", version: undefined },
    ) as unknown as {
      queryFn: (c: { client: typeof client }) => Promise<LayerLoad<{ geo: unknown }>>
    }
    await expect(opts.queryFn({ client })).resolves.toMatchObject({ state: "ready", data: { geo } })
  })

  it("keys its value frames on the record version the geometry was read from", async () => {
    const client = {
      fetchQuery: async (q: { queryKey: readonly unknown[] }) => {
        if (q.queryKey.includes("map-geo")) return { ...geoOf(["a"]), version: "geo-read" }
        throw new Error("not under test")
      },
    }
    const opts = networkType.load(
      { kind: "network", path: "n.nc" } as never,
      { carrier: "AC" } as never,
      { projectId: "p", version: "board-hash" },
    ) as unknown as {
      queryFn: (c: { client: typeof client }) => Promise<LayerLoad<NetworkData>>
    }
    const load = await opts.queryFn({ client })
    if (load.state !== "ready") throw new Error(`expected a ready load, got ${load.state}`)
    expect(load.data.query.version).toBe("geo-read")
  })
})
