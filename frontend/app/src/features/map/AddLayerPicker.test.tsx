/** The add-layer picker, driven through the Layers pane's "+" and Repair… entries. */
import { mapDoc } from "@/test/fixtures/documents"
import { cleanup, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { MapLayerSpec, MapSources, MapSpec } from "@/lib/api/types"
import {
  PROJECT,
  renderApp,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { useMapDocStore } from "./doc"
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

  it("adds a .geojson as geometry", async () => {
    setup([])
    await openAdd()
    await userEvent.click(await screen.findByText("regions.geojson"))
    await waitFor(() => expect(draft()[0]).toMatchObject({ type: "geometry" }))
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

  it("adds a network as capacity_map", async () => {
    setup([])
    await openAdd()
    await userEvent.click(await screen.findByText("base"))
    await waitFor(() =>
      expect(draft()[0]).toMatchObject({
        type: "capacity_map",
        source: { kind: "network", path: "networks/base.nc" },
      }),
    )
  })

  it("groups the entries and leaves out unsupported files", async () => {
    setup([])
    await openAdd()
    await screen.findByText("Run files")
    expect(screen.getByText("Networks")).toBeInTheDocument()
    expect(screen.getByText("Project files")).toBeInTheDocument()
    expect(screen.queryByText("notes.txt")).toBeNull()
  })

  it("filters by name", async () => {
    setup([])
    const search = await openAdd()
    await screen.findByText("cf.tif")
    await userEvent.type(search, "region")
    expect(screen.queryByText("cf.tif")).toBeNull()
    expect(screen.getByText("regions.geojson")).toBeInTheDocument()
  })

  it("shows each source's path and searches it as well as the name", async () => {
    setup([])
    const search = await openAdd()
    expect(await screen.findByText("geo/regions.geojson")).toBeInTheDocument()
    await userEvent.type(search, "geo/")
    expect(screen.queryByText("cf.tif")).toBeNull()
    expect(screen.getByText("regions.geojson")).toBeInTheDocument()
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
