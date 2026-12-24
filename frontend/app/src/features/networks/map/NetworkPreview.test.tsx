/** The network tab's map section over a fake canvas: one network layer on the engine, the old map's behavior. */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { MapCanvasProps } from "@/components/map"
import type {
  ComponentDataResponse,
  MapGeoResponse,
  MapSnapshotsResponse,
  MapSourcesResponse,
} from "@/lib/api/types"
import {
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  EMPTY_SOURCE_VALUES,
  NETWORK_ENTRY,
  renderApp,
  stubFetch,
} from "@/test/query-harness"
import { networkKeys } from "@/lib/api/queries/networks"
import { TabProvider, type TabDescriptor, type TabEntry } from "@/workspace"
import { resetLayoutStore, seedTabs, tabStateOf } from "@/workspace/layout/test-support"
import NetworkPreview from "./NetworkPreview"

// `real` mounts the actual engine surface instead of the recording stand-in.
const canvas = vi.hoisted(() => ({
  props: null as MapCanvasProps | null,
  real: false,
  webgl2: true,
  handle: { fit: vi.fn(), flyTo: vi.fn() },
}))

vi.mock("@/components/map", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/components/map")>()
  return {
    ...original,
    MapCanvas: (props: MapCanvasProps) => {
      canvas.props = props
      if (props.handleRef && "current" in props.handleRef) props.handleRef.current = canvas.handle
      if (canvas.real) return <original.MapCanvas {...props} />
      return <div data-testid="map-canvas">{props.children}</div>
    },
  }
})

const openAsMap = vi.hoisted(() => ({
  fn: null as ((seed: unknown) => void) | null,
}))

vi.mock("@/features/map", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/features/map")>()),
  useOpenAsMap: () => openAsMap.fn,
}))

vi.mock("@/components/map/webgl", () => ({
  webgl2Available: () => canvas.webgl2,
}))

const GEO: MapGeoResponse = {
  ...EMPTY_MAP_GEO,
  carrier: "AC",
  carriers: ["AC", "gas"],
  locations: {
    name: ["A", "B"],
    bus: ["A", "B"],
    x: [0, 10],
    y: [0, 10],
    country: [null, null],
    v_nom: [null, null],
  },
  edges: {
    name: ["L1"],
    component: ["Line"],
    carrier: [null],
    loc0: ["A"],
    loc1: ["B"],
    x0: [0],
    y0: [0],
    x1: [10],
    y1: [10],
    length: [1],
    geometry: [null],
  },
}

const SNAPSHOTS: MapSnapshotsResponse = {
  datetime: true,
  horizon: null,
  offered: ["all"],
  snapshots: [],
  steps: {},
}

/** The carrier table the colour registry reads on mount, empty so every carrier falls back to the palette. */
const CARRIERS: ComponentDataResponse = {
  component: "Carrier",
  attributes: {},
  columns: [],
  dtypes: {},
  index: [],
  data: [],
  limit: 500,
  offset: 0,
  total: 0,
}

const CAPACITY_SOURCES: MapSourcesResponse = {
  statistics: {
    bus: [
      {
        name: "optimal_capacity",
        ref: "s:optimal_capacity",
        kind: "statistic",
        location: "statistic",
        dtype: "numeric",
        aggregation: "sum",
        default: null,
        signed: false,
        time_varying: false,
        unit: "MW",
        label: "Optimal capacity",
        description: null,
      },
    ],
  },
  attributes: {},
}

let http: ReturnType<typeof stubFetch>

const DESC: TabDescriptor = { kind: "network", path: "n1", projectId: "p1" }
const stored = () => ({ state: tabStateOf(DESC) })

/** The one layer's group, as the canvas receives it. */
const scene = () => canvas.props!.groups![0].scene

function Harness() {
  return (
    <TabProvider groupId="g1" desc={DESC}>
      <NetworkPreview projectId="p1" path="n1" />
    </TabProvider>
  )
}

function mountTab(fields: TabEntry["state"]["fields"] = {}) {
  seedTabs([DESC], { fields })
  return renderApp(<Harness />, { stub: http })
}

async function setup(fields: TabEntry["state"]["fields"] = {}) {
  mountTab(fields)
  await waitFor(() => expect(canvas.props?.groups?.[0]?.scene.points).toHaveLength(2))
}

beforeEach(() => {
  canvas.props = null
  canvas.real = false
  canvas.webgl2 = true
  openAsMap.fn = null
  canvas.handle.fit.mockClear()
  canvas.handle.flyTo.mockClear()
  resetLayoutStore()
  http = stubFetch()
  http.route("/api/v1/projects/p1/networks", { data: [] })
  http.route("/api/v1/projects/p1/networks/detail", {
    ...NETWORK_ENTRY,
    path: "n1",
    effective_role: "owner",
  })
  http.route("/api/v1/projects/p1/networks/map", GEO)
  http.route("/api/v1/projects/p1/networks/map/sources", EMPTY_MAP_SOURCES)
  http.route("/api/v1/projects/p1/networks/map/snapshots", SNAPSHOTS)
  http.route("/api/v1/projects/p1/networks/components/Carrier", CARRIERS)
})

describe("NetworkPreview", () => {
  it("hides Open as map while the hook returns null", async () => {
    await setup()
    expect(screen.queryByRole("button", { name: "Open as map" })).not.toBeInTheDocument()
  })

  it("calls the hook once per click with the tab's seed", async () => {
    const open = vi.fn()
    openAsMap.fn = open
    http.route("/api/v1/projects/p1/networks", {
      data: [{ ...NETWORK_ENTRY, path: "n1", name: "Base grid" }],
    })
    await setup({ carrier: "AC", t: "snapshot:1" })
    const button = await screen.findByRole("button", { name: "Open as map" })
    await userEvent.click(button)
    expect(open).toHaveBeenCalledTimes(1)
    await userEvent.click(button)
    expect(open).toHaveBeenCalledTimes(2)
    expect(open.mock.calls[0][0]).toMatchObject({
      version: 1,
      name: "Base grid",
      clock: { step: "snapshot", at: 1 },
      layers: [
        {
          source: { kind: "network", path: "n1" },
          params: { carrier: "AC" },
          visible: true,
        },
      ],
    })
  })

  it("still renders the tab with a notice in the map's place when the browser has no WebGL2", async () => {
    canvas.real = true
    canvas.webgl2 = false
    await setup()
    expect(await screen.findByText(/needs WebGL2/)).toBeInTheDocument()
  })

  it("still draws the geometry when the sources read fails", async () => {
    http.route("/api/v1/projects/p1/networks/map/sources", { detail: "Sources unavailable" }, 500)
    mountTab()
    await waitFor(() => expect(scene().points.map((p) => p.id)).toEqual(["A", "B"]))
    expect(screen.queryByText(/sources unavailable/i)).not.toBeInTheDocument()
  })

  it("shows a notice when a channel's values read fails", async () => {
    http.route("/api/v1/projects/p1/networks/map/sources", CAPACITY_SOURCES)
    http.route("/api/v1/projects/p1/networks/map/values", { detail: "Values unavailable" }, 500)
    mountTab()
    expect(await screen.findByText(/values unavailable/i)).toBeInTheDocument()
  })

  it("hands the engine one point per location, one line per edge, and the payload's bounds to fit", async () => {
    await setup()
    expect(scene().points.map((p) => p.id)).toEqual(["A", "B"])
    expect(scene().lines.map((l) => l.id)).toEqual(["Line:L1"])
    expect(canvas.props!.fitBounds).toEqual({
      west: 0,
      south: 0,
      east: 10,
      north: 10,
    })
    expect(canvas.props!.viewport).toBeNull()
    expect(canvas.props!.mode).toBe("pan")
  })

  it("selects a picked bus, shows its inspector, and jumps to tables through the nav fields", async () => {
    await setup()
    act(() => canvas.props!.onPick({ kind: "point", id: "A", layer: "network" }, { shift: false }))
    expect(await screen.findByRole("button", { name: "Show in tables" })).toBeInTheDocument()
    expect(stored().state.scratch).toEqual({
      map: { active: "network", keys: ["bus:A"] },
    })
    expect(scene().points.find((p) => p.id === "A")!.ring).toBe(true)

    await userEvent.click(screen.getByRole("button", { name: "Show in tables" }))
    expect(stored().state.fields).toEqual({
      section: "tables",
      component: "Bus",
      row: "A",
    })
    expect(stored().state.scratch).toEqual({
      map: { active: "network", keys: ["bus:A"] },
    })
  })

  it("counts the selection in the toolbar and clears it", async () => {
    await setup()
    act(() => canvas.props!.onPick({ kind: "point", id: "A", layer: "network" }, { shift: false }))
    expect(await screen.findByText("1 selected")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Clear selection" }))
    expect(stored().state.scratch).toEqual({
      map: { active: "network", keys: [] },
    })
  })

  it("writes a toolbar edit to its URL field", async () => {
    await setup()
    await userEvent.click(screen.getByRole("combobox"))
    await userEvent.click(await screen.findByRole("option", { name: "gas" }))
    expect(stored().state.fields).toEqual({ carrier: "gas" })
  })

  it("shows the carrier picker once, with the More popover open", async () => {
    await setup()
    await userEvent.click(screen.getByRole("button", { name: /More/ }))
    await screen.findByText("Encoding")
    expect(screen.getAllByRole("combobox")).toHaveLength(1)
  })

  it("toggles a branch layer's hidden field from the palette's layers menu", async () => {
    await setup()
    await userEvent.click(screen.getByRole("button", { name: "Layers" }))
    await userEvent.click(await screen.findByRole("menuitemcheckbox", { name: "Line" }))
    expect(stored().state.fields).toEqual({ hidden: "Line%3A" })
    await waitFor(() => expect(scene().hidden).toEqual(new Set(["Line:"])))
  })

  it("starts a lasso from the palette and hands the canvas the mode", async () => {
    await setup()
    await userEvent.click(screen.getByRole("button", { name: "Lasso select" }))
    expect(canvas.props!.mode).toBe("lasso")
  })

  it("flies to a searched bus and selects it", async () => {
    await setup()
    await userEvent.click(screen.getByRole("button", { name: "Search buses" }))
    await userEvent.type(await screen.findByPlaceholderText("Search buses…"), "B")
    await userEvent.click(await screen.findByRole("button", { name: "B" }))
    expect(stored().state.scratch).toEqual({
      map: { active: "network", keys: ["bus:B"] },
    })
    expect(canvas.handle.flyTo).toHaveBeenCalledWith([10, 10], 7)
  })

  it("fits the network from the palette", async () => {
    await setup()
    await userEvent.click(screen.getByRole("button", { name: "Fit to network" }))
    expect(canvas.handle.fit).toHaveBeenCalled()
  })

  it("writes the reported camera to v", async () => {
    await setup()
    act(() =>
      canvas.props!.onViewport(
        { center: [1, 2], zoom: 5 },
        { west: 0, south: 0, east: 2, north: 4 },
      ),
    )
    expect(stored().state.fields).toEqual({ v: "1.000,2.000,5.0" })
  })

  it("passes a stored v back as the viewport", async () => {
    await setup({ v: "3.000,4.000,6.0" })
    expect(canvas.props!.viewport).toEqual({ center: [3, 4], zoom: 6 })
  })

  it("draws from an old link's text fields", async () => {
    http.route("/api/v1/projects/p1/networks/map/sources", CAPACITY_SOURCES)
    http.route("/api/v1/projects/p1/networks/map/values", {
      ...EMPTY_SOURCE_VALUES,
      unit: "MW",
      members: ["A"],
      values: [[5]],
    })
    await setup({ size: "s:optimal_capacity", scale: "2", t: "0" })
    expect(screen.getByRole("button", { name: /Size – Optimal capacity/ })).toBeInTheDocument()
  })

  it("covers the canvas on z-raised when no bus has coordinates, under the widget frame", async () => {
    http.route("/api/v1/projects/p1/networks/map", {
      ...GEO,
      locations: {
        ...GEO.locations,
        name: [],
        bus: [],
        x: [],
        y: [],
        country: [],
        v_nom: [],
      },
    })
    mountTab()
    const cover = await screen.findByText(/no buses with usable coordinates/i)
    expect(cover).toHaveClass("z-raised")
    const frame = cover.parentElement!.querySelector(".\\@container")!
    expect(frame).toHaveClass("z-raised")
    expect(cover.compareDocumentPosition(frame) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it("keeps the loaded map after a background listing refetch fails", async () => {
    http.route("/api/v1/projects/p1/networks", {
      data: [{ ...NETWORK_ENTRY, path: "n1" }],
    })
    const { client } = mountTab()
    await waitFor(() => expect(canvas.props?.groups?.[0]?.scene.points).toHaveLength(2))
    http.route("/api/v1/projects/p1/networks", { detail: "boom" }, 500)
    await act(() => client.refetchQueries({ queryKey: networkKeys.list("p1") }).catch(() => {}))
    await waitFor(() => expect(client.getQueryState(networkKeys.list("p1"))?.status).toBe("error"))
    expect(client.getQueryData(networkKeys.list("p1"))).toBeTruthy()
    expect(scene().points).toHaveLength(2)
  })

  it("shows the skeleton on the first load, before any group is drawn", async () => {
    http.route("/api/v1/projects/p1/networks/map", () => new Promise(() => {}))
    const { container } = mountTab()
    await waitFor(() => expect(container.querySelector("[data-pane-skeleton]")).toBeTruthy())
    expect(canvas.props?.groups ?? []).toHaveLength(0)
  })

  it("keeps the drawn group, with no skeleton over it, while another carrier's geometry loads", async () => {
    const { container } = mountTab()
    await waitFor(() => expect(canvas.props?.groups?.[0]?.scene.points).toHaveLength(2))
    http.route("/api/v1/projects/p1/networks/map", () => new Promise(() => {}))
    await userEvent.click(screen.getByRole("combobox"))
    await userEvent.click(await screen.findByRole("option", { name: "gas" }))
    await waitFor(() => expect(stored().state.fields).toEqual({ carrier: "gas" }))
    await waitFor(() =>
      expect(http.requests.filter((r) => r.url.includes("carrier=gas"))).not.toHaveLength(0),
    )
    expect(container.querySelector("[data-pane-skeleton]")).toBeNull()
    expect(canvas.props!.groups).toHaveLength(1)
  })
})
