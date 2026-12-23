/** The Map tab composed over a recording stand-in for the engine. */
import { mapDoc } from "@/test/fixtures/documents"
import type { QueryClient } from "@tanstack/react-query"
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { MapCanvasProps, ScenePick } from "@/components/map"
import { projectQuery } from "@/lib/api/queries/projects"
import type { ChartRenderResponse, MapLayerSpec, MapSpec } from "@/lib/api/types"
import {
  PROJECT,
  renderApp,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { Stage, TabProvider, type TabDescriptor } from "@/workspace"
import { resetLayoutStore, seedTabs, tabStateOf } from "@/workspace/layout/test-support"
import { useMapDocStore } from "./doc"
import { layerSpecOf } from "@/test/fixtures/map/layer-fixture"
import { useMapUiStore } from "./ui"
import MapTab from "./MapTab"
import { activeLayer } from "@/test/fixtures/map/tab-fixture"

const canvas = vi.hoisted(() => ({ props: null as MapCanvasProps | null }))

vi.mock("@/components/map", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/components/map")>()
  return {
    ...original,
    MapCanvas: (props: MapCanvasProps) => {
      canvas.props = props
      return <div data-testid="map-canvas">{props.children}</div>
    },
  }
})

const modules = import.meta.glob<ChartRenderResponse>("@gallery-fixtures/*.json", {
  eager: true,
  import: "default",
})
const fixture = (name: string): ChartRenderResponse => {
  const hit = Object.entries(modules).find(([file]) => file.endsWith(`/${name}.json`))
  if (!hit) throw new Error(`no fixture ${name}`)
  return hit[1]
}

const FIXTURES = ["grid.cells", "geometry.points"]
const BOUNDS = { west: 0, south: 0, east: 1, north: 1 }

const layer = (name: string, extra: Partial<MapLayerSpec> = {}): MapLayerSpec =>
  layerSpecOf(`e-${name}`, fixture(name).definition, extra)

const mapOf = (spec: Partial<MapSpec> = {}, version = 1) =>
  mapDoc({ name: "Plan", body: { version: 1, layers: [], ...spec }, version })

const DESC: TabDescriptor = { kind: "map", projectId: "p1", mapId: "m1" }
const stored = () => ({ state: tabStateOf(DESC) })

function Harness({ real = false }: { real?: boolean }) {
  if (real)
    return (
      <>
        <button type="button">Outside the pane</button>
        <Stage empty={null} />
      </>
    )
  return (
    <>
      <button type="button">Outside the pane</button>
      <div data-group-id="g1">
        <TabProvider groupId="g1" desc={DESC}>
          <MapTab />
        </TabProvider>
      </div>
    </>
  )
}

let http: FetchStub
const puts = () => http.requests.filter((r) => r.method === "PUT")

function setup(
  spec: Partial<MapSpec> = {},
  opts: {
    role?: "viewer" | "editor"
    fail?: boolean
    missing?: string[] /* fixture names */
    fields?: Record<string, string>
    real?: boolean /* render inside a real stage group card */
  } = {},
) {
  seedTabs([DESC], { fields: opts.fields ?? {} })
  http.route("/api/v1/projects/p1", {
    ...PROJECT,
    id: "p1",
    effective_role: opts.role ?? "editor",
  })
  if (opts.fail) http.route("/api/v1/projects/p1/documents/m1", { detail: "boom" }, 500)
  else
    http.route("/api/v1/projects/p1/documents/m1", (req: { method: string }) =>
      req.method === "PUT" ? mapOf(spec, 2) : mapOf(spec),
    )
  http.route("/api/v1/projects/p1/map-layers/render", (req: { body: unknown }) => {
    // The render body carries the source, not the layer id, so a fixture is found by its path.
    const { source } = (req.body as { layer: MapLayerSpec }).layer
    const name = FIXTURES.find((n) => layer(n).source.path === source.path)!
    if (opts.missing?.includes(name)) return { state: "missing", path: source.path }
    return { state: "ready", hash: "h", chart: fixture(name) }
  })
  const client = testQueryClient()
  renderApp(<Harness real={opts.real} />, { stub: http, client })
  return client
}

/** Resolves once the project role is cached, which decides editability. */
const roleLoaded = (client: QueryClient) =>
  waitFor(() => expect(client.getQueryState(projectQuery("p1").queryKey)?.status).toBe("success"))

beforeEach(() => {
  canvas.props = null
  resetLayoutStore()
  useMapDocStore.setState(useMapDocStore.getInitialState())
  useMapUiStore.setState(useMapUiStore.getInitialState())
  http = stubFetch()
})

describe("MapTab", () => {
  it("opens the layers drawer from the palette toggle and closes it with Escape", async () => {
    setup({ layers: [layer("grid.cells", { name: "Wind" })] })
    expect(screen.queryByRole("region", { name: "Layers" })).not.toBeInTheDocument()
    await userEvent.click(await screen.findByRole("button", { name: "Layers" }))
    expect(await screen.findByRole("region", { name: "Layers" })).toBeInTheDocument()
    expect(await screen.findByText("Wind")).toBeInTheDocument()
    await userEvent.keyboard("{Escape}")
    expect(screen.queryByRole("region", { name: "Layers" })).not.toBeInTheDocument()
  })

  it("closes the drawer with Escape inside a real stage group card", async () => {
    setup({ layers: [layer("grid.cells", { name: "Wind" })] }, { real: true })
    await userEvent.click(await screen.findByRole("button", { name: "Layers" }))
    await screen.findByRole("region", { name: "Layers" })
    await userEvent.keyboard("{Escape}")
    expect(screen.queryByRole("region", { name: "Layers" })).not.toBeInTheDocument()
  })

  it("leaves the drawer open on an Escape from outside its pane", async () => {
    setup({ layers: [] })
    await userEvent.click(await screen.findByRole("button", { name: "Layers" }))
    await screen.findByRole("region", { name: "Layers" })
    await userEvent.click(screen.getByRole("button", { name: "Outside the pane" }))
    await userEvent.keyboard("{Escape}")
    expect(screen.getByRole("region", { name: "Layers" })).toBeInTheDocument()
  })

  it("closes the open drawer with its toggle", async () => {
    setup({ layers: [] })
    const toggle = await screen.findByRole("button", { name: "Layers" })
    await userEvent.click(toggle)
    await screen.findByRole("region", { name: "Layers" })
    await userEvent.click(screen.getByRole("button", { name: "Layers" }))
    expect(screen.queryByRole("region", { name: "Layers" })).not.toBeInTheDocument()
  })

  it("opens the add-layer picker from the empty map when no Layers view is mounted", async () => {
    http.route("/api/v1/projects/p1/map-sources", {
      networks: [{ name: "base", path: "networks/base.nc" }],
      run_files: [],
      project_files: [],
    })
    setup({ layers: [] })
    await userEvent.click(await screen.findByRole("button", { name: "Add a layer" }))
    expect(await screen.findByPlaceholderText("Search sources…")).toBeInTheDocument()
    expect(await screen.findByText("base")).toBeInTheDocument()
    expect(useMapUiStore.getState().byMap.m1?.picker).toEqual({
      mode: "add",
      host: "g1",
    })
  })

  it("keeps the basemap control on an empty map, without Fit", async () => {
    setup({ layers: [] })
    expect(await screen.findByRole("button", { name: "Basemap" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Fit" })).not.toBeInTheDocument()
  })

  it("draws a stored spec's layers bottom-first", async () => {
    setup({ layers: [layer("grid.cells"), layer("geometry.points")] })
    await waitFor(() => expect(canvas.props?.groups).toHaveLength(2))
    expect(canvas.props!.groups!.map((g) => g.id)).toEqual(["e-grid.cells", "e-geometry.points"])
    expect(canvas.props!.interleaved).toBe(true)
    expect(canvas.props!.groups![0]!.pick).toBe("stack")
  })

  it("does not draw a layer whose source is missing", async () => {
    setup({ layers: [layer("grid.cells"), layer("geometry.points")] }, { missing: ["grid.cells"] })
    await waitFor(() => expect(canvas.props?.groups).toHaveLength(1))
    expect(canvas.props!.groups![0]!.id).toBe("e-geometry.points")
  })

  it("shows one hover block per layer where two overlap", async () => {
    setup({
      layers: [layer("grid.cells", { name: "Wind" }), layer("geometry.points", { name: "Plants" })],
    })
    await waitFor(() => expect(canvas.props?.groups).toHaveLength(2))
    const picks = [
      { kind: "shape", id: "0", layer: "e-geometry.points" },
      { kind: "cell", id: "grid", layer: "e-grid.cells", column: 0, row: 0 },
    ] as ScenePick[]
    act(() => canvas.props!.onHover({ pick: picks[0]!, picks, x: 40, y: 30 }))
    const card = screen.getByTestId("map-hover")
    expect(card).toHaveTextContent("Plants")
    expect(card).toHaveTextContent("Wind")
  })

  describe("selection", () => {
    const pickOf = (id: string) =>
      ({ kind: "cell", id: "grid", layer: id, column: 0, row: 0 }) as ScenePick
    const two = () => setup({ layers: [layer("grid.cells"), layer("geometry.points")] })

    it("selects the layer a canvas pick belongs to and shows its legend card", async () => {
      two()
      await waitFor(() => expect(canvas.props?.groups).toHaveLength(2))
      expect(screen.queryByRole("region", { name: "Legend card" })).not.toBeInTheDocument()
      act(() => canvas.props!.onPick(pickOf("e-grid.cells"), { shift: false }))
      expect(activeLayer()).toBe("e-grid.cells")
      expect(await screen.findByRole("region", { name: "Legend card" })).toBeInTheDocument()
    })

    it("ignores a click on empty canvas", async () => {
      two()
      await waitFor(() => expect(canvas.props?.groups).toHaveLength(2))
      act(() => canvas.props!.onPick(null, { shift: false }))
      expect(activeLayer()).toBeNull()
    })

    it("reopens a collapsed legend card on a pick and leaves the sheet as it was", async () => {
      two()
      await waitFor(() => expect(canvas.props?.groups).toHaveLength(2))
      act(() => canvas.props!.onPick(pickOf("e-grid.cells"), { shift: false }))
      await userEvent.click(await screen.findByRole("button", { name: "Collapse legend" }))
      expect(screen.getByRole("button", { name: "Expand legend" })).toBeInTheDocument()
      act(() => canvas.props!.onPick(pickOf("e-geometry.points"), { shift: false }))
      expect(await screen.findByRole("button", { name: "Collapse legend" })).toBeInTheDocument()
      expect(useMapUiStore.getState().byMap.m1?.sheet).toBe(false)
      expect(screen.queryByRole("complementary", { name: "Layer properties" })).toBeNull()
    })

    it("overlays the sheet on a narrow frame instead of squeezing the map", async () => {
      two()
      await waitFor(() => expect(canvas.props?.groups).toHaveLength(2))
      act(() => canvas.props!.onPick(pickOf("e-grid.cells"), { shift: false }))
      await userEvent.click(await screen.findByRole("button", { name: "Show properties" }))
      const wrapper = (await screen.findByRole("complementary", { name: "Layer properties" }))
        .parentElement!
      expect(wrapper).toHaveClass("absolute", "@3xl:static")
    })

    it("hides the legend card while the sheet is open", async () => {
      two()
      await waitFor(() => expect(canvas.props?.groups).toHaveLength(2))
      act(() => canvas.props!.onPick(pickOf("e-grid.cells"), { shift: false }))
      await screen.findByRole("region", { name: "Legend card" })
      await userEvent.click(screen.getByRole("button", { name: "Show properties" }))
      expect(
        await screen.findByRole("complementary", { name: "Layer properties" }),
      ).toBeInTheDocument()
      expect(screen.queryByRole("region", { name: "Legend card" })).not.toBeInTheDocument()
      act(() => canvas.props!.onPick(pickOf("e-geometry.points"), { shift: false }))
      expect(useMapUiStore.getState().byMap.m1?.sheet).toBe(true)
      await userEvent.click(screen.getByRole("button", { name: "Close properties" }))
      expect(await screen.findByRole("region", { name: "Legend card" })).toBeInTheDocument()
    })
  })

  it("mounts no floating layer panel", async () => {
    setup({ layers: [layer("grid.cells")] })
    await waitFor(() => expect(canvas.props?.groups).toHaveLength(1))
    expect(
      screen.queryByRole("button", { name: /Close layers|Show layers/ }),
    ).not.toBeInTheDocument()
    expect(screen.queryByRole("listitem")).not.toBeInTheDocument()
  })

  it("starts from the spec's camera and prefers the URL cam", async () => {
    setup({
      layers: [layer("grid.cells")],
      camera: { center: [5, 6], zoom: 4 },
    })
    await waitFor(() => expect(canvas.props?.viewport).toEqual({ center: [5, 6], zoom: 4 }))
  })

  it("prefers the URL cam over the spec's camera", async () => {
    setup(
      { layers: [layer("grid.cells")], camera: { center: [5, 6], zoom: 4 } },
      { fields: { cam: "1.000,2.000,3.0" } },
    )
    await waitFor(() => expect(canvas.props?.viewport).toEqual({ center: [1, 2], zoom: 3 }))
  })

  it("fits to bounds on first open when there is no camera", async () => {
    setup({ layers: [layer("grid.cells")] })
    await waitFor(() => expect(canvas.props?.groups).toHaveLength(1))
    expect(canvas.props!.viewport).toBeNull()
    expect(canvas.props!.fitBounds).not.toBeNull()
  })

  it("saves an editor's camera move to the spec and the URL", async () => {
    const client = setup({ layers: [layer("grid.cells")] })
    await waitFor(() => expect(canvas.props?.groups).toHaveLength(1))
    // Wait until the project role has arrived, so the move counts as an editor's.
    await waitFor(() => expect(useMapDocStore.getState().drafts.m1).toBeTruthy())
    await roleLoaded(client)
    // The first report is the engine's own fit, not a user move.
    act(() => canvas.props!.onViewport({ center: [0.5, 0.5], zoom: 2 }, BOUNDS))
    act(() => canvas.props!.onViewport({ center: [1, 2], zoom: 3 }, BOUNDS))
    expect(stored().state.fields.cam).toBe("1.000,2.000,3.0")
    await waitFor(() => expect(puts()).toHaveLength(1), { timeout: 3000 })
    expect((puts()[0]!.body as { body: MapSpec }).body.camera).toEqual({
      center: [1, 2],
      zoom: 3,
    })
  })

  it("sends no PUT for the first fit, then saves a later user move", async () => {
    const client = setup({ layers: [layer("grid.cells")] })
    await waitFor(() => expect(canvas.props?.groups).toHaveLength(1))
    await roleLoaded(client)
    act(() => canvas.props!.onViewport({ center: [0.5, 0.5], zoom: 2 }, BOUNDS))
    await new Promise((r) => setTimeout(r, 900))
    expect(puts()).toHaveLength(0)
    act(() => canvas.props!.onViewport({ center: [1, 2], zoom: 3 }, BOUNDS))
    await waitFor(() => expect(puts()).toHaveLength(1), { timeout: 3000 })
  })

  it("does not save a URL cam that differs from the saved camera", async () => {
    const client = setup(
      { layers: [layer("grid.cells")], camera: { center: [5, 6], zoom: 4 } },
      { fields: { cam: "1.000,2.000,3.0" } },
    )
    await waitFor(() => expect(canvas.props?.viewport).toEqual({ center: [1, 2], zoom: 3 }))
    await roleLoaded(client)
    // The engine jumps to the given viewport and reports where it landed.
    act(() => canvas.props!.onViewport({ center: [1, 2], zoom: 3 }, BOUNDS))
    act(() => canvas.props!.onViewport({ center: [1, 2], zoom: 3 }, BOUNDS))
    await new Promise((r) => setTimeout(r, 900))
    expect(puts()).toHaveLength(0)
    act(() => canvas.props!.onViewport({ center: [7, 8], zoom: 5 }, BOUNDS))
    await waitFor(() => expect(puts()).toHaveLength(1), { timeout: 3000 })
  })

  it("keeps a viewer's camera move out of the document", async () => {
    const client = setup({ layers: [layer("grid.cells")] }, { role: "viewer" })
    await waitFor(() => expect(canvas.props?.groups).toHaveLength(1))
    await roleLoaded(client)
    act(() => canvas.props!.onViewport({ center: [1, 2], zoom: 3 }, BOUNDS))
    expect(stored().state.fields.cam).toBe("1.000,2.000,3.0")
    await new Promise((r) => setTimeout(r, 900))
    expect(puts()).toHaveLength(0)
  })

  it("shows an error state with Retry when the map fails to load", async () => {
    setup({}, { fail: true })
    expect(await screen.findByText("The map could not be loaded")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add a layer" })).not.toBeInTheDocument()
  })

  it("hides Add a layer from a viewer of an empty map", async () => {
    const client = setup({ layers: [] }, { role: "viewer" })
    await screen.findByRole("button", { name: "Basemap" })
    await roleLoaded(client)
    expect(screen.queryByRole("button", { name: "Add a layer" })).not.toBeInTheDocument()
  })

  it("describes an empty map in one sentence", async () => {
    setup({ layers: [] })
    expect(await screen.findByText("This map has nothing to draw yet")).toBeInTheDocument()
  })

  it("opens one add-layer picker when the map is in both groups", async () => {
    seedTabs([DESC])
    http.route("/api/v1/projects/p1", {
      ...PROJECT,
      id: "p1",
      effective_role: "editor",
    })
    http.route("/api/v1/projects/p1/documents/m1", mapOf({ layers: [] }))
    http.route("/api/v1/projects/p1/map-sources", {
      networks: [],
      run_files: [],
      project_files: [],
    })
    renderApp(
      <>
        <TabProvider groupId="g1" desc={DESC}>
          <MapTab />
        </TabProvider>
        <TabProvider groupId="g2" desc={DESC}>
          <MapTab />
        </TabProvider>
      </>,
      { stub: http, client: testQueryClient() },
    )
    const [first] = await screen.findAllByRole("button", {
      name: "Add a layer",
    })
    await userEvent.click(first!)
    await screen.findAllByPlaceholderText("Search sources…")
    expect(screen.getAllByPlaceholderText("Search sources…")).toHaveLength(1)
  })
})
