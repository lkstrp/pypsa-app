/** The Inputs section reads its board once more when the run settles, after polling stops. */
import { fireEvent, screen, waitFor } from "@testing-library/react"
import { useState } from "react"
import { describe, expect, it, vi } from "vitest"
import { fixture } from "@/test/fixtures/charts/test-fixtures"
import { boardKeys } from "@/lib/api/queries"
import {
  recordInvalidations,
  renderApp,
  routeAuth,
  routeProject,
  stubFetch,
} from "@/test/query-harness"
import { PROJECT, PROJECT_ID, RUN_ID, run } from "./RunPage.test.fixtures"
import { CompareSection, InputsSection } from "./sections"

function Harness() {
  const [status, setStatus] = useState<"RUNNING" | "COMPLETED">("RUNNING")
  return (
    <>
      <button type="button" onClick={() => setStatus("COMPLETED")}>
        settle
      </button>
      <InputsSection entity={run({ status, run_folder: FOLDER })} />
    </>
  )
}

const FOLDER = "test"
const NO_INPUTS_YET = "The run has written no input files yet."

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

describe("InputsSection geo figure", () => {
  it("renders an input figure inline with no map actions", async () => {
    const http = stubFetch()
    routeAuth(http)
    routeProject(http, PROJECT)
    const payload = fixture("grid.cells")
    http.route("/api/v1/charts/render", payload)
    http.route(`/api/v1/projects/${PROJECT_ID}/boards/inputs`, () => ({
      scope_kind: "inputs",
      scope_id: FOLDER,
      name: FOLDER,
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
    }))
    renderApp(<InputsSection entity={run({ run_folder: FOLDER })} />, { stub: http })
    await screen.findByRole("button", { name: "Fullscreen" })
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(screen.queryByRole("button", { name: "Open on map" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
  })
})

describe("InputsSection", () => {
  it("reads the inputs board of the run's folder", async () => {
    const http = stubFetch()
    routeAuth(http)
    routeProject(http, PROJECT)
    http.route(`/api/v1/projects/${PROJECT_ID}/boards/inputs`, () => ({
      scope_kind: "inputs",
      scope_id: FOLDER,
      name: FOLDER,
      version: "v1",
      figures: [],
      hidden: [],
      skipped: [],
      missing: [],
    }))
    renderApp(<InputsSection entity={run({ run_folder: FOLDER })} />, { stub: http })
    await waitFor(() =>
      expect(http.requests.some((r) => r.path.endsWith("/boards/inputs"))).toBe(true),
    )
    const request = http.requests.find((r) => r.path.endsWith("/boards/inputs"))
    expect(request?.url).toContain("scope_id=test")
  })

  it("shows the reason and makes no request for a run without a folder", async () => {
    const http = stubFetch()
    routeAuth(http)
    routeProject(http, PROJECT)
    renderApp(<InputsSection entity={run({ run_folder: null })} />, { stub: http })
    expect(await screen.findByText("This run has no run folder of its own.")).toBeInTheDocument()
    expect(http.requests.some((r) => r.path.includes("/boards/"))).toBe(false)
  })

  it("shows an empty state while the run folder holds no input files yet", async () => {
    const http = stubFetch()
    routeAuth(http)
    routeProject(http, PROJECT)
    http.route(
      `/api/v1/projects/${PROJECT_ID}/boards/inputs`,
      { detail: "Run 'test' not found." },
      404,
    )
    renderApp(<InputsSection entity={run({ run_folder: FOLDER })} />, { stub: http })
    expect(await screen.findByText(NO_INPUTS_YET)).toBeInTheDocument()
    expect(screen.queryByText("The figures could not be loaded")).not.toBeInTheDocument()
  })

  it("invalidates the run board when the run turns terminal, not before", async () => {
    const http = stubFetch()
    routeAuth(http)
    routeProject(http, PROJECT)
    http.route(`/api/v1/projects/${PROJECT_ID}/boards/inputs`, () => ({
      scope_kind: "inputs",
      scope_id: FOLDER,
      name: FOLDER,
      version: "v1",
      figures: [],
      hidden: [],
      skipped: [],
      missing: [],
    }))
    const { client } = renderApp(<Harness />, { stub: http })
    const seen = recordInvalidations(client)
    await waitFor(() =>
      expect(
        client.getQueryData(boardKeys.board(PROJECT_ID, "inputs", FOLDER, null)),
      ).toBeDefined(),
    )
    expect(seen).toEqual([])
    fireEvent.click(screen.getByText("settle"))
    await waitFor(() => expect(seen).toContainEqual(boardKeys.all(PROJECT_ID)))
  })
})

describe("CompareSection", () => {
  it("invalidates the boards when the run turns terminal", async () => {
    const http = stubFetch()
    routeAuth(http)
    routeProject(http, PROJECT)
    http.route(`/api/v1/projects/${PROJECT_ID}/boards/compare`, () => ({
      scope_kind: "compare",
      scope_id: RUN_ID,
      name: "run",
      version: "v1",
      figures: [],
      hidden: [],
      skipped: [],
      missing: [],
    }))
    const { client } = renderApp(<CompareHarness />, { stub: http })
    await waitFor(() =>
      expect(
        client.getQueryData(boardKeys.board(PROJECT_ID, "compare", RUN_ID, null)),
      ).toBeDefined(),
    )
    const before = http.requests.filter((r) => r.path.endsWith("/boards/compare")).length
    fireEvent.click(screen.getByRole("button", { name: "settle" }))
    await waitFor(() =>
      expect(
        http.requests.filter((r) => r.path.endsWith("/boards/compare")).length,
      ).toBeGreaterThan(before),
    )
  })
})

function CompareHarness() {
  const [status, setStatus] = useState<"RUNNING" | "COMPLETED">("RUNNING")
  return (
    <>
      <button type="button" onClick={() => setStatus("COMPLETED")}>
        settle
      </button>
      <CompareSection entity={run({ status })} />
    </>
  )
}
