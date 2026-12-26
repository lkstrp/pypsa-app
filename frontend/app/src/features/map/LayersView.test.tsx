/** The Layers pane of the map's sidebar view: rows, selection, eye, menu, reorder, viewer. */
import { mapDoc } from "@/test/fixtures/documents"
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { ChartRenderResponse, MapLayerSpec, MapSpec } from "@/lib/api/types"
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
  const map = mapDoc({ name: "Plan", body: spec })
  http.route("/api/v1/projects/p1", {
    ...PROJECT,
    id: "p1",
    effective_role: opts.role ?? "editor",
  })
  http.route("/api/v1/projects/p1/documents/m1", map)
  http.route("/api/v1/projects/p1/map-sources", {
    networks: [],
    run_files: [],
    project_files: [],
  })
  if (opts.renderError) {
    http.route("/api/v1/projects/p1/map-layers/render", { detail: opts.renderError }, 400)
  } else {
    http.route("/api/v1/projects/p1/map-layers/render", (req: { body: unknown }) => {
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

  it("gives a viewer rows without controls and leaves a missing baseline hash alone", async () => {
    const { path } = layer("grid.cells").source
    const client = setup([layer("grid.cells", { source: { kind: "file", path } })], {
      role: "viewer",
    })
    await screen.findByText("grid.cells")
    await waitFor(() =>
      expect(http.requests.some((r) => r.path === "/api/v1/projects/p1/map-layers/render")).toBe(
        true,
      ),
    )
    // Once nothing is in flight the role is known, so the controls stay away for good.
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(draft()[0]!.source.hash).toBeUndefined()
    expect(screen.queryByRole("button", { name: "Add layer" })).toBeNull()
    expect(screen.queryByRole("button", { name: /Reorder/ })).toBeNull()
    expect(screen.queryByRole("button", { name: /Actions for/ })).toBeNull()
    expect(screen.queryByRole("button", { name: /^(Hide|Show) / })).toBeNull()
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

  it("hints at an empty list and opens the add picker from the plus", async () => {
    setup([])
    expect(await screen.findByText("No layers yet")).toBeInTheDocument()
    await userEvent.click(await screen.findByRole("button", { name: "Add layer" }))
    expect(useMapUiStore.getState().byMap.m1!.picker).toEqual({ mode: "add" })
  })

  it("shows a failed layer render in its row", async () => {
    setup([layer("grid.cells")], { renderError: "Render exploded" })
    await screen.findByText("grid.cells")
    expect(await screen.findByRole("img", { name: "Render exploded" })).toBeInTheDocument()
  })

  it("offers Retry when the map read failed and there is no draft", async () => {
    http.route("/api/v1/projects/p1", { ...PROJECT, id: "p1", effective_role: "editor" })
    http.route("/api/v1/projects/p1/documents/m1", { detail: "boom" }, 500)
    seedMapTab()
    renderApp(
      <InMapTab>
        <LayersView desc={{ kind: "map", projectId: "p1", mapId: "m1" }} />
      </InMapTab>,
      { stub: http, client: testQueryClient() },
    )
    const reads = () =>
      http.requests.filter((r) => r.path === "/api/v1/projects/p1/documents/m1").length
    const retry = await screen.findByRole("button", { name: "Retry" })
    expect(screen.queryByText("No layers yet")).toBeNull()
    const before = reads()
    await userEvent.click(retry)
    await screen.findByRole("button", { name: "Retry" })
    expect(reads()).toBeGreaterThan(before)
  })
})
