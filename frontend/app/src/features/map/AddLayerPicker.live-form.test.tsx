/** A geometry file a run holds live when picked starts on the form its file draws once settled. */
import { mapDoc } from "@/test/fixtures/documents"
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { act } from "@testing-library/react"
import { beforeEach, expect, it, vi } from "vitest"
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
import { InMapTab, seedMapTab } from "@/test/fixtures/map/tab-fixture"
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

let http: FetchStub
const draft = () => useMapDocStore.getState().drafts.m1!.spec.layers!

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
    { stub: http, client: testQueryClient() },
  )
}

const openAdd = async () => {
  await userEvent.click(await screen.findByRole("button", { name: "Add layer" }))
  return screen.findByPlaceholderText("Search sources…")
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  useMapDocStore.setState(useMapDocStore.getInitialState())
  useMapUiStore.setState(useMapUiStore.getInitialState())
  http = stubFetch()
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
  const live = {
    detail: "live",
    state: "live",
    code: "live",
    path: "geo/regions.geojson",
  }
  let releasePoints!: () => void
  const pointsGate = new Promise<void>((r) => (releasePoints = r))
  let choropleths = 0
  let settled = false
  http.route(
    "/api/v1/projects/p1/map-layers/render",
    async (request: { body: unknown }) => {
      const form = (
        (request.body as { layer: MapLayerSpec }).layer.params as {
          form: string
        }
      ).form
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
    const form = (
      (request.body as { layer: MapLayerSpec }).layer.params as {
        form: string
      }
    ).form
    if (form !== "points") throw new Error("the choropleth form cannot draw Point features")
    return { state: "missing", path: "geo/regions.geojson" }
  })
  releasePoints()
  await act(async () => {
    await vi.advanceTimersByTimeAsync(20000)
  })
  await waitFor(() => expect(draft()[0]).toMatchObject({ params: { form: "points" } }))
})
