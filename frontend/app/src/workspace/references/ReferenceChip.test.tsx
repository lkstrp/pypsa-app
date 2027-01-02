/**
 * The inline chip an entity reference directive renders as, a link with a
 * hover card once the id resolves against the active project, or a plain
 * span once it clearly does not.
 */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ReportDocument } from "@/lib/api/types"
import { reportDoc } from "@/test/fixtures/documents"
import { NETWORK_ENTRY, RUN, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { focusedRef, useLayoutStore } from "@/workspace"
import { NetworkCard } from "./cards"
import { isRefKind, type NetworkRefEntity } from "./kinds"
import { ReferenceChip } from "./ReferenceChip"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useLayoutStore.setState({ projects: {}, activeProjectId: "p1" })
  // RunCard's hover body counts the run's own networks off the project
  // listing, so every test needs a standing route for it.
  http.route("/api/v1/projects/p1/networks", { data: [] })
})

afterEach(() => {
  useLayoutStore.setState({ projects: {}, activeProjectId: null })
  vi.useRealTimers()
})

const setup = (kind: "run" | "network" | "report", id: string) =>
  renderApp(<ReferenceChip kind={kind} id={id} />, { stub: http })

const REPORT: ReportDocument = reportDoc({
  id: "rep1",
  name: "Overview",
  slug: "overview",
  project_id: "p1",
  markdown: [
    "# Title",
    "",
    "Some excerpt text.",
    "",
    "## Section one",
    "",
    '::chart{id="x"}',
    "",
    "## Section two",
    "",
  ].join("\n"),
})

describe("ReferenceChip", () => {
  it("renders a resolved run as a link with its configfile label and a status dot", async () => {
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      configfile: "config/test/config.validator.yaml",
    })
    setup("run", "r1")

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", "/projects/p1/runs/r1")
    expect(link).toHaveTextContent("config/test/config.validator.yaml")
    expect(screen.getByRole("img", { name: "Completed" })).toBeInTheDocument()
    // The chip takes the size and colour of the prose around it.
    expect(link).not.toHaveClass("text-2xs")
    expect(link).not.toHaveClass("text-muted-foreground")
  })

  it("renders a resolved network with its name and the PyPSA icon", async () => {
    // The ref id is the path, quotes included.
    const path = 'results/"special".record'
    http.route("/api/v1/projects/p1/networks", {
      data: [{ path, name: "Base network", state: "ready", origin: "workflow" }],
    })
    const { container } = setup("network", path)

    expect(await screen.findByText("Base network")).toBeInTheDocument()
    // The PyPSA mark is drawn by hand as a triangle with a node at each corner.
    // The three <circle> nodes are unique to it among the icons a chip can show.
    expect(container.querySelectorAll("svg circle")).toHaveLength(3)
  })

  it("says network missing for a network path the listing no longer holds", async () => {
    http.route("/api/v1/projects/p1/networks", { data: [] })
    setup("network", "results/gone.record")

    expect(await screen.findByText("Network missing")).toBeInTheDocument()
    expect(screen.queryByRole("link")).toBeNull()
  })

  it("renders a 404 as a not-found span with no link", async () => {
    http.route("/api/v1/runs/deadbeef-0000-0000-0000-000000000000", { detail: "not found" }, 404)
    setup("run", "deadbeef-0000-0000-0000-000000000000")

    expect(await screen.findByText("Run deadbeef not found")).toBeInTheDocument()
    expect(screen.queryByRole("link")).toBeNull()
  })

  it("treats an entity from another project as not found and never shows its name", async () => {
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p2",
      configfile: "other-project-config.yaml",
    })
    setup("run", "r1")

    expect(await screen.findByText("Run r1 not found")).toBeInTheDocument()
    expect(screen.queryByText("other-project-config.yaml")).toBeNull()
  })

  it("shows the hover card only after the trigger delay, and Esc closes it", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      configfile: "config/test/config.validator.yaml",
    })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    setup("run", "r1")

    const link = await screen.findByRole("link")
    await user.hover(link)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    expect(screen.queryByText("Run · Completed")).toBeNull()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })
    expect(await screen.findByText("Run · Completed")).toBeInTheDocument()

    vi.useRealTimers()
    await userEvent.keyboard("{Escape}")
    await waitFor(() => expect(screen.queryByText("Run · Completed")).toBeNull())
  })

  it("shows the report card's excerpt and section/chart counts", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/projects/p1/documents/rep1", REPORT)
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    setup("report", "rep1")

    const link = await screen.findByRole("link")
    expect(link).toHaveTextContent("Overview")
    await user.hover(link)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })

    expect(await screen.findByText("Some excerpt text.")).toBeInTheDocument()
    expect(screen.getByText("2 sections · 1 charts")).toBeInTheDocument()
    vi.useRealTimers()
  })

  it("opens a run of the project as a tab on click", async () => {
    http.route("/api/v1/runs/r1", { ...RUN, id: "r1", project_id: "p1", configfile: null })
    useLayoutStore.getState().setActiveProject("p1")
    renderApp(
      <>
        <ReferenceChip kind="run" id="r1" />
        <LocationProbe />
      </>,
      { stub: http, route: "/projects/p1" },
    )

    const link = await screen.findByRole("link")
    expect(link).toHaveAttribute("href", "/projects/p1/runs/r1")
    // Without a config file the workflow's repo names it.
    expect(link).toHaveTextContent("pypsa-eur")
    await userEvent.click(link)
    expect(focusedRef(useLayoutStore.getState())).toEqual({ kind: "run", id: "r1" })
    expect(screen.getByTestId("location").textContent).toBe("/projects/p1")
  })
})

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

describe("isRefKind", () => {
  it("accepts the table's reference kinds and nothing else", () => {
    for (const kind of ["network", "report", "run"]) expect(isRefKind(kind)).toBe(true)
    for (const kind of ["dashboard", "", "Network"]) expect(isRefKind(kind)).toBe(false)
  })
})

const NETWORK: NetworkRefEntity = {
  path: "results/networks/base.record",
  name: "Base network",
  state: "ready",
  origin: "workflow",
  run_id: "r1",
  projectId: "p1",
}

describe("NetworkCard", () => {
  beforeEach(() => {
    // The card reads the listing and the record detail; the detail
    // answers "no such record" unless a test routes its own.
    http.route("/api/v1/projects/p1/networks", { data: [] })
    http.route("/api/v1/projects/p1/networks/detail", { detail: "not found" }, 404)
  })

  it("counts the record's snapshots, buses and components", async () => {
    http.route("/api/v1/projects/p1/networks/detail", {
      ...NETWORK_ENTRY,
      path: NETWORK.path,
      snapshot_count: 24,
      components_count: { Bus: 5, Generator: 3, Line: 4 },
    })
    http.route("/api/v1/runs/r1", { ...RUN, id: "r1", project_id: "p1" })
    renderApp(<NetworkCard entity={NETWORK} />, { stub: http })

    expect((await screen.findByText("Snapshots")).parentElement).toHaveTextContent("24")
    expect(screen.getByText("Buses").parentElement).toHaveTextContent("5")
    expect(screen.getByText("Components").parentElement).toHaveTextContent("12")
  })

  it("shows a placeholder, then the source run's configfile once it resolves", async () => {
    http.route("/api/v1/runs/r1", {
      ...RUN,
      id: "r1",
      project_id: "p1",
      status: "COMPLETED",
      configfile: "config/test/config.validator.yaml",
    })
    renderApp(<NetworkCard entity={NETWORK} />, { stub: http })

    expect(screen.getByText("…")).toBeInTheDocument()
    expect(await screen.findByText("config/test/config.validator.yaml")).toBeInTheDocument()
    expect(screen.queryByText("…")).toBeNull()
  })

  it("shows not found instead of a stuck placeholder when the source run lookup errors", async () => {
    http.route("/api/v1/runs/r1", { detail: "not found" }, 404)
    renderApp(<NetworkCard entity={NETWORK} />, { stub: http })

    expect(await screen.findByText("not found")).toBeInTheDocument()
    expect(screen.queryByText("…")).toBeNull()
  })
})
