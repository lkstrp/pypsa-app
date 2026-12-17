/** The Layers pane of the map's sidebar view: rows, selection, eye, menu, reorder, viewer. */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { ChartRenderResponse, MapLayerSpec, MapResponse, MapSpec } from "@/lib/api/types"
import {
  PROJECT,
  renderApp,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { useMapDocStore } from "./doc"
import { layerSpecOf } from "@/test/fixtures/map/layer-fixture"
import { useMapUiStore } from "./ui"
import LayersView from "./LayersView"
import { InMapTab, activeLayer, seedMapTab } from "@/test/fixtures/map/tab-fixture"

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
const layer = (name: string, extra: Partial<MapLayerSpec> = {}): MapLayerSpec =>
  layerSpecOf(`e-${name}`, fixture(name).definition, { name, ...extra })

let http: FetchStub
const draft = () => useMapDocStore.getState().drafts.m1!.spec.layers!

function setup(
  layers: MapLayerSpec[],
  opts: {
    role?: "viewer" | "editor"
    missing?: string[]
    renderError?: string
  } = {},
) {
  const spec: MapSpec = { version: 1, layers }
  const map: MapResponse = {
    id: "m1",
    name: "Plan",
    project_id: "p1",
    spec,
    created_at: "2026-08-04T10:00:00",
    updated_at: "2026-08-04T10:00:00",
  }
  http.route("/api/v1/projects/p1", {
    ...PROJECT,
    id: "p1",
    effective_role: opts.role ?? "editor",
  })
  http.route("/api/v1/maps/m1", map)
  http.route("/api/v1/maps/sources", {
    networks: [],
    run_files: [],
    project_files: [],
  })
  if (opts.renderError) {
    http.route("/api/v1/maps/layers/render", { detail: opts.renderError }, 400)
  } else {
    http.route("/api/v1/maps/layers/render", (req: { body: unknown }) => {
      const { source } = (req.body as { layer: MapLayerSpec }).layer
      const name = FIXTURES.find((n) => layer(n).source.path === source.path)!
      if (opts.missing?.includes(name)) return { state: "missing", path: source.path }
      return { state: "ready", hash: "fresh", chart: fixture(name) }
    })
  }
  seedMapTab()
  const client = testQueryClient()
  renderApp(
    <InMapTab>
      <LayersView desc={{ kind: "map", projectId: "p1", mapId: "m1" }} />
    </InMapTab>,
    {
      stub: http,
      client,
    },
  )
  return client
}

const rowOf = (name: string) => screen.getByText(name).closest("[role=button]") as HTMLElement

beforeEach(() => {
  useMapDocStore.setState(useMapDocStore.getInitialState())
  useMapUiStore.setState(useMapUiStore.getInitialState())
  http = stubFetch()
})

describe("LayersView", () => {
  it("hints when the map has no layers", async () => {
    setup([])
    expect(await screen.findByText("No layers yet")).toBeInTheDocument()
  })

  it("lists the layers top-first and selects on click", async () => {
    setup([layer("grid.cells"), layer("geometry.points")])
    const rows = await screen.findAllByRole("button", {
      name: /^(grid|geometry)\./,
    })
    expect(rows.map((r) => r.textContent)).toEqual(
      expect.arrayContaining([expect.stringContaining("geometry.points")]),
    )
    expect(rows[0]!.textContent).toContain("geometry.points")
    await userEvent.click(rowOf("grid.cells"))
    expect(activeLayer()).toBe("e-grid.cells")
    expect(rowOf("grid.cells")).toHaveAttribute("aria-current", "true")
  })

  it("the eye toggles visible", async () => {
    setup([layer("grid.cells")])
    await userEvent.click(await screen.findByRole("button", { name: "Hide grid.cells" }))
    expect(draft()[0]!.visible).toBe(false)
    await userEvent.click(screen.getByRole("button", { name: "Show grid.cells" }))
    expect(draft()[0]!.visible).toBe(true)
  })

  it("Mark as seen stores the current hash", async () => {
    setup([layer("grid.cells")])
    const row = await screen.findByText("grid.cells")
    await screen.findByRole("img", { name: "Source changed" })
    await userEvent.click(
      within(row.closest("[role=button]") as HTMLElement).getByRole("button", {
        name: "Actions for grid.cells",
      }),
    )
    await userEvent.click(await screen.findByRole("menuitem", { name: "Mark as seen" }))
    expect(draft()[0]!.source.hash).toBe("fresh")
    await waitFor(() => expect(screen.queryByRole("img", { name: "Source changed" })).toBeNull())
  })

  it("an editor saves the first ready hash of a layer that has none", async () => {
    const { path } = layer("grid.cells").source
    setup([layer("grid.cells", { source: { kind: "file", path } })])
    await waitFor(() => expect(draft()[0]!.source.hash).toBe("fresh"))
    expect(screen.queryByRole("img", { name: "Source changed" })).toBeNull()
  })

  it("a viewer leaves a missing baseline hash alone", async () => {
    const { path } = layer("grid.cells").source
    const client = setup([layer("grid.cells", { source: { kind: "file", path } })], {
      role: "viewer",
    })
    await screen.findByText("grid.cells")
    await waitFor(() =>
      expect(http.requests.some((r) => r.path === "/api/v1/maps/layers/render")).toBe(true),
    )
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(draft()[0]!.source.hash).toBeUndefined()
  })

  it("a missing row offers Repair and opens the repair picker", async () => {
    setup([layer("grid.cells")], { missing: ["grid.cells"] })
    await screen.findByRole("img", { name: "Source missing" })
    await userEvent.click(screen.getByRole("button", { name: "Actions for grid.cells" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Repair…" }))
    expect(useMapUiStore.getState().byMap.m1!.picker).toEqual({
      mode: "repair",
      layerId: "e-grid.cells",
    })
  })

  it("renames inline", async () => {
    setup([layer("grid.cells")])
    await userEvent.click(await screen.findByRole("button", { name: "Actions for grid.cells" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    await userEvent.type(
      screen.getByLabelText("Rename grid.cells"),
      "{Control>}a{/Control}Wind{Enter}",
    )
    expect(draft()[0]!.name).toBe("Wind")
  })

  it("the grip reorders through moveLayers", async () => {
    setup([layer("grid.cells"), layer("geometry.points")])
    const grip = await screen.findByRole("button", {
      name: "Reorder geometry.points",
    })
    grip.focus()
    await userEvent.keyboard("{ArrowDown}")
    expect(draft().map((l) => l.id)).toEqual(["e-geometry.points", "e-grid.cells"])
  })

  it("the plus opens the add picker", async () => {
    setup([])
    await userEvent.click(await screen.findByRole("button", { name: "Add layer" }))
    expect(useMapUiStore.getState().byMap.m1!.picker).toEqual({ mode: "add" })
  })

  it("gives a viewer rows without plus, grip, menu or eye", async () => {
    setup([layer("grid.cells")], { role: "viewer" })
    await screen.findByText("grid.cells")
    await waitFor(() => expect(useMapDocStore.getState().drafts.m1).toBeDefined())
    expect(screen.queryByRole("button", { name: "Add layer" })).toBeNull()
    expect(screen.queryByRole("button", { name: /Reorder/ })).toBeNull()
    expect(screen.queryByRole("button", { name: /Actions for/ })).toBeNull()
    expect(screen.queryByRole("button", { name: /^(Hide|Show) / })).toBeNull()
  })

  it("shows a failed layer render in its row", async () => {
    setup([layer("grid.cells")], { renderError: "Render exploded" })
    await screen.findByText("grid.cells")
    await waitFor(() =>
      expect(screen.getByRole("region", { name: "Layers" }).textContent).toMatch(
        /Render exploded|error|failed/i,
      ),
    )
  })
})
