/** The add-layer picker, driven through the Layers pane's "+" and Repair… entries. */
import { mapDoc } from "@/test/fixtures/documents"
import { act, cleanup, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { MapLayerSpec, MapSources, MapSpec } from "@/lib/api/types"
import {
  PROJECT,
  renderApp,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { useMapDocStore } from "./doc"
import { LAYER_TYPES } from "./layers/registry"
import LayersView from "./LayersView"
import { InMapTab, activeLayer, seedMapTab } from "@/test/fixtures/map/tab-fixture"
import { useMapUiStore } from "./ui"

const SOURCES: MapSources = {
  networks: [{ name: "base", path: "networks/base.nc" }],
  run_files: [
    {
      name: "cf.tif",
      path: "runs/cf.tif",
      run_id: "00000000-0000-0000-0000-000000000001",
    },
  ],
  project_files: [
    { name: "regions.geojson", path: "geo/regions.geojson" },
    { name: "notes.txt", path: "notes.txt" },
  ],
}

const GRID = {
  id: "g1",
  type: "grid",
  name: "Wind",
  source: { kind: "file", path: "old.tif", hash: "h" },
  params: { form: "cells", query: { band: 2 } },
  visible: true,
} as MapLayerSpec

let http: FetchStub
const draft = () => useMapDocStore.getState().drafts.m1!.spec.layers!
const ui = () => useMapUiStore.getState().byMap.m1!

function setup(layers: MapLayerSpec[]) {
  const spec: MapSpec = { version: 1, layers }
  const map = mapDoc({ name: "Plan", body: spec })
  http.route("/api/v1/projects/p1", {
    ...PROJECT,
    id: "p1",
    effective_role: "editor",
  })
  http.route("/api/v1/projects/p1/documents/m1", map)
  http.route("/api/v1/projects/p1/map-sources", SOURCES)
  http.route("/api/v1/projects/p1/map-layers/render", {
    state: "missing",
    path: "old.tif",
  })
  seedMapTab()
  renderApp(
    <InMapTab>
      <LayersView desc={{ kind: "map", projectId: "p1", mapId: "m1" }} />
    </InMapTab>,
    {
      stub: http,
      client: testQueryClient(),
    },
  )
}

const openAdd = async () => {
  await userEvent.click(await screen.findByRole("button", { name: "Add layer" }))
  return screen.findByPlaceholderText("Search sources…")
}

beforeEach(() => {
  useMapDocStore.setState(useMapDocStore.getInitialState())
  useMapUiStore.setState(useMapUiStore.getInitialState())
  http = stubFetch()
})

describe("AddLayerPicker", () => {
  it("adds a .tif as grid on top, selected, with the sheet open", async () => {
    setup([{ ...GRID, id: "other" }])
    await openAdd()
    await userEvent.click(await screen.findByText("cf.tif"))
    await waitFor(() => expect(draft()).toHaveLength(2))
    const added = draft()[1]!
    expect(added).toMatchObject({
      type: "grid",
      source: { kind: "file", path: "runs/cf.tif" },
      visible: true,
    })
    expect(activeLayer()).toBe(added.id)
    expect(ui().sheet).toBe(true)
    expect(ui().picker).toBeNull()
  })

  it.each(["constructor", "__proto__"])("draws the default icon for the type %s", async (type) => {
    const inferType = vi.spyOn(LAYER_TYPES, "inferType").mockReturnValue(type)
    setup([])
    await openAdd()
    const option = (await screen.findByText("cf.tif")).closest('[role="option"]')!
    expect(option.querySelector("svg.lucide-shapes")).not.toBeNull()
    inferType.mockRestore()
  })

  it("starts a geometry layer on the form its file draws", async () => {
    setup([])
    http.route("/api/v1/projects/p1/map-layers/render", (request) => {
      const { layer } = request.body as { layer: MapLayerSpec }
      if ((layer.params as { form: string }).form !== "points")
        throw new Error("the choropleth form cannot draw Point features")
      return { state: "missing", path: "geo/regions.geojson" }
    })
    await openAdd()
    await userEvent.click(await screen.findByText("regions.geojson"))
    await waitFor(() => expect(draft()[0]).toMatchObject({ params: { form: "points" } }))
  })

  it("groups and searches the sources by path, adds a network as capacity_map and a .geojson as geometry", async () => {
    setup([])
    const search = await openAdd()
    expect(await screen.findByText("geo/regions.geojson")).toBeInTheDocument()
    for (const heading of ["Networks", "Run files", "Project files"])
      expect(screen.getByText(heading)).toBeInTheDocument()
    expect(screen.queryByText("notes.txt")).toBeNull()
    await userEvent.type(search, "geo/")
    expect(screen.queryByText("cf.tif")).toBeNull()
    expect(screen.getByText("regions.geojson")).toBeInTheDocument()

    await userEvent.clear(search)
    await userEvent.click(await screen.findByText("base"))
    await waitFor(() =>
      expect(draft()[0]).toMatchObject({
        type: "capacity_map",
        source: { kind: "network", path: "networks/base.nc" },
      }),
    )

    await openAdd()
    await userEvent.click(await screen.findByText("regions.geojson"))
    await waitFor(() => expect(draft().map((l) => l.type)).toEqual(["capacity_map", "geometry"]))
  })

  it("still seeds a layer's params after the tab is closed, and saves them", async () => {
    setup([])
    let release!: () => void
    const gate = new Promise<void>((resolve) => (release = resolve))
    http.route("/api/v1/projects/p1/map-layers/render", async (request) => {
      await gate
      const { layer } = request.body as { layer: MapLayerSpec }
      if ((layer.params as { form: string }).form !== "points")
        throw new Error("the choropleth form cannot draw Point features")
      return { state: "missing", path: "geo/regions.geojson" }
    })
    await openAdd()
    await userEvent.click(await screen.findByText("regions.geojson"))
    await waitFor(() => expect(draft()).toHaveLength(1))
    cleanup()
    release()
    await waitFor(() =>
      expect(
        http.requests.some(
          (r) => r.method === "PUT" && JSON.stringify(r.body).includes('"form":"points"'),
        ),
      ).toBe(true),
    )
  })

  it("repairs a grid layer with the sources it accepts, keeping params and type", async () => {
    setup([GRID])
    await screen.findByRole("img", { name: "Source missing" })
    await userEvent.click(screen.getByRole("button", { name: "Actions for Wind" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Repair…" }))
    await screen.findByText("cf.tif")
    expect(screen.queryByText("regions.geojson")).toBeNull()
    expect(screen.queryByText("base")).toBeNull()
    await userEvent.click(screen.getByText("cf.tif"))
    await waitFor(() => expect(draft()[0]!.source.path).toBe("runs/cf.tif"))
    expect(draft()[0]).toMatchObject({
      id: "g1",
      type: "grid",
      params: GRID.params,
    })
    expect(draft()).toHaveLength(1)
    expect(screen.queryByPlaceholderText("Search sources…")).toBeNull()
  })
})

/** A geometry file a run holds live when picked starts on the form its file draws once settled. */
describe("a file a run holds live", () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
  })

  it("starts a geometry layer on the form its file draws once the file has settled", async () => {
    setup([])
    const live = {
      detail: "live",
      state: "live",
      code: "live",
      path: "geo/regions.geojson",
    }
    http.route("/api/v1/projects/p1/map-layers/render", live, 409)
    await openAdd()
    await userEvent.click(await screen.findByText("regions.geojson"))
    await waitFor(() => expect(draft()).toHaveLength(1))
    const renders = () =>
      http.requests.filter((r) => r.path === "/api/v1/projects/p1/map-layers/render").length
    await waitFor(() => expect(renders()).toBeGreaterThanOrEqual(3))
    // Only the points form draws Point features.
    http.route("/api/v1/projects/p1/map-layers/render", (request) => {
      const { layer } = request.body as { layer: MapLayerSpec }
      if ((layer.params as { form: string }).form !== "points")
        throw new Error("the choropleth form cannot draw Point features")
      return { state: "missing", path: "geo/regions.geojson" }
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000)
    })
    await waitFor(() => expect(draft()[0]).toMatchObject({ params: { form: "points" } }))
  })

  it("re-probes when the default form's query settles while a later probe is pending", async () => {
    setup([])
    const live = { detail: "live", state: "live", code: "live", path: "geo/regions.geojson" }
    let releasePoints!: () => void
    const pointsGate = new Promise<void>((r) => (releasePoints = r))
    let choropleths = 0
    let settled = false
    http.route(
      "/api/v1/projects/p1/map-layers/render",
      async (request: { body: unknown }) => {
        const form = ((request.body as { layer: MapLayerSpec }).layer.params as { form: string })
          .form
        if (form === "choropleth") {
          choropleths += 1
          // The first answer is the probe's; the layer's own poll then settles on a plain failure.
          if (choropleths > 1) {
            settled = true
            throw new Error("the choropleth form cannot draw Point features")
          }
          return live
        }
        if (form === "points") await pointsGate
        return live
      },
      409,
    )
    await openAdd()
    await userEvent.click(await screen.findByText("regions.geojson"))
    await waitFor(() => expect(draft()).toHaveLength(1))
    // The layer's own render polls the live default form while the points probe hangs.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000)
    })
    await waitFor(() => expect(settled).toBe(true))
    // Now the file is settled: only points draws.
    http.route("/api/v1/projects/p1/map-layers/render", (request: { body: unknown }) => {
      const form = ((request.body as { layer: MapLayerSpec }).layer.params as { form: string }).form
      if (form !== "points") throw new Error("the choropleth form cannot draw Point features")
      return { state: "missing", path: "geo/regions.geojson" }
    })
    releasePoints()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(20000)
    })
    await waitFor(() => expect(draft()[0]).toMatchObject({ params: { form: "points" } }))
  })
})
