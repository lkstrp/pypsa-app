/** The network tab's Results section, its figures drawn inline and Adjust from one. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { useActiveSessions } from "@/features/assistant"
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
      missing: [],
    })
    renderApp(<ResultsSection entity={entity} />, { stub: http })
    await screen.findByRole("button", { name: "Fullscreen" })
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(screen.queryByRole("button", { name: "Open on map" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
  })

  it("asks for a change of a figure only on this board", async () => {
    useActiveSessions.setState({ pendingMessage: {} })
    const http = stubFetch()
    routeProject(http, PROJECT)
    const payload = fixture("statistics.bar")
    http.route("/api/v1/charts/render", payload)
    const place = `network:${entity.path}#results/e1`
    http.route("/api/v1/projects/p1/boards/results", {
      scope_kind: "results",
      scope_id: entity.path,
      name: "base",
      version: "v1",
      figures: [
        {
          entry_id: "e1",
          slug: null,
          title: "Capacity",
          gist: null,
          origin: "catalogue",
          document: null,
          definition: payload.definition,
        },
      ],
      hidden: [],
      skipped: [],
      missing: [],
    })
    http.route("/api/v1/projects/p1/uses", [
      { holder: "board", address: place, title: "base", pinned: false, session_id: null },
      {
        holder: "report",
        address: "report:r1#charts/d1",
        title: "Q3 review",
        pinned: false,
        session_id: null,
      },
    ])
    renderApp(<ResultsSection entity={entity} />, { stub: http })

    await userEvent.click(await screen.findByRole("button", { name: "Adjust" }))
    await userEvent.click(await screen.findByRole("button", { name: "Change only here" }))
    await userEvent.type(screen.getByLabelText("What to change"), "stack it{Enter}")

    expect(useActiveSessions.getState().pendingMessage.p1).toBe(
      `Adjust the chart "Capacity" (chart ${place}, scope ${place}): stack it`,
    )
  })
})
