/** The network tab's Results section renders an input figure inline, with no map actions. */
import { screen, waitFor } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { fixture } from "@/test/fixtures/charts/test-fixtures"
import { PROJECT, renderApp, routeProject, stubFetch } from "@/test/query-harness"
import type { NetworkDescriptor } from "./kind"
import { ResultsSection } from "./sections"

const setOption = vi.hoisted(() => vi.fn())

vi.mock("echarts", () => ({
  init: vi.fn(() => ({
    setOption,
    dispose: vi.fn(),
    getWidth: () => 0,
    getHeight: () => 0,
    resize: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
    getDom: vi.fn(),
  })),
  registerMap: vi.fn(),
}))

const entity = { projectId: "p1", path: "results/networks/base.record" } as NetworkDescriptor

describe("ResultsSection", () => {
  it("renders an input figure inline with no map actions", async () => {
    const http = stubFetch()
    routeProject(http, PROJECT)
    const payload = fixture("grid.cells")
    http.route("/api/v1/charts/render", payload)
    http.route("/api/v1/projects/p1/boards/results", {
      scope_kind: "results",
      scope_id: entity.path,
      name: "base",
      version: "v1",
      figures: [
        {
          entry_id: "e1",
          slug: null,
          title: "Grid",
          gist: null,
          origin: "catalogue",
          document: null,
          definition: payload.definition,
        },
      ],
      hidden: [],
      skipped: [],
    })
    renderApp(<ResultsSection entity={entity} />, { stub: http })
    await screen.findByRole("button", { name: "Fullscreen" })
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(screen.queryByRole("button", { name: "Open on map" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
  })
})
