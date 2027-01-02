/** NetworkTab wired to TabPage and NETWORK_KIND: section bar, fallback to Results, palette gating. */
import type { ReactNode } from "react"
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { QueryBoundary } from "@/components/QueryBoundary"
import { TabProvider } from "@/workspace"
import type { TabDescriptor, TabEntry } from "@/workspace"
import { useNetworkDetail } from "@/lib/api/queries"
import { resetLayoutStore, seedTabs, tabStateOf } from "@/workspace/layout/test-support"
import { tabCommands } from "@/shell/commands"
import { NETWORK_ENTRY, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import NetworkTab from "./NetworkTab"

const NETWORK_ID = "n1"

vi.mock("@/features/boards", () => ({
  BoardView: ({
    scopeId,
    renderExtra,
  }: {
    scopeId: string
    renderExtra: (address: string) => ReactNode
  }) => (
    <div data-testid="board-view">
      board:{scopeId}
      {renderExtra("chart:c1")}
    </div>
  ),
}))

vi.mock("@/features/assistant", () => ({
  AddToReportMenu: ({ projectId, address }: { projectId: string; address: string }) => (
    <div data-testid="add-to-report" data-project={projectId}>
      {address}
    </div>
  ),
  requestChatMessage: () => {},
}))

vi.mock("@/features/networks/tables/TablesView", () => ({
  default: ({ path }: { path: string }) => <div data-testid="tables-view">tables:{path}</div>,
}))

// The preview uses real maplibre/deck.gl and is tested on its own, this file
// only covers the frame's wiring.
vi.mock("@/features/networks/map/NetworkPreview", () => ({
  default: ({ path }: { path: string }) => <div data-testid="map-view">map:{path}</div>,
}))

const DESC: TabDescriptor = { kind: "network", path: NETWORK_ID, projectId: "p1" }
const tabCtx = {
  projectId: "p1",
  canEdit: true,
  open: () => {},
  startRename: () => {},
  queryClient: new QueryClient(),
  item: undefined,
}
const entryOf = () => ({ state: tabStateOf(DESC) })

/** Reads the live tab entry from the store, so a section write re-renders the page. */
function Harness() {
  return (
    <TabProvider groupId="g1" desc={DESC}>
      <QueryBoundary>
        <NetworkTab />
      </QueryBoundary>
    </TabProvider>
  )
}

const setup = (fields: TabEntry["state"]["fields"] = {}) => {
  seedTabs([DESC], { fields, scratch: {} })

  renderApp(<Harness />, { stub: http })
}

let http: FetchStub

beforeEach(() => {
  resetLayoutStore()
  vi.useRealTimers()
  http = stubFetch()
  http.route("/api/v1/projects/p1/networks/detail", {
    ...NETWORK_ENTRY,
    path: NETWORK_ID,
    effective_role: "owner",
  })
  http.route("/api/v1/projects/p1/networks", { data: [{ ...NETWORK_ENTRY, path: NETWORK_ID }] })
})

describe("NetworkTab", () => {
  it("lists Results, Map and Tables in the section bar, Results selected by default", async () => {
    setup()
    expect(await screen.findByRole("tab", { name: "Results" })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(screen.getByRole("tab", { name: "Map" })).toHaveAttribute("aria-selected", "false")
    expect(screen.getByRole("tab", { name: "Tables" })).toHaveAttribute("aria-selected", "false")
    expect(await screen.findByTestId("board-view")).toHaveTextContent(`board:${NETWORK_ID}`)
    expect(screen.queryByTestId("map-view")).not.toBeInTheDocument()
  })

  it("hands the Results menu the project and the figure's address", async () => {
    setup()
    const menu = await screen.findByTestId("add-to-report")
    expect(menu).toHaveAttribute("data-project", "p1")
    expect(menu).toHaveTextContent("chart:c1")
  })

  it("renders the map when the tab arrives with section map", async () => {
    setup({ section: "map" })
    expect(await screen.findByTestId("map-view")).toHaveTextContent(`map:${NETWORK_ID}`)
    expect(screen.getByRole("tab", { name: "Map" })).toHaveAttribute("aria-selected", "true")
  })

  it("lands on the preview when Show Map runs on a network tab", async () => {
    setup()
    await screen.findByTestId("board-view")
    act(() =>
      tabCommands(DESC, tabCtx)
        .find((c) => c.id === "tab.section.map")!
        .run({} as never),
    )
    expect(await screen.findByTestId("map-view")).toHaveTextContent(`map:${NETWORK_ID}`)
    expect(entryOf()?.state.fields).toMatchObject({ section: "map" })
  })

  it("writes section: tables into the tab state and renders TablesView on click", async () => {
    setup()
    await userEvent.click(await screen.findByRole("tab", { name: "Tables" }))

    await waitFor(() => expect(entryOf()?.state.fields.section).toBe("tables"))
    expect(await screen.findByTestId("tables-view")).toHaveTextContent(`tables:${NETWORK_ID}`)
    expect(screen.getByRole("tab", { name: "Tables" })).toHaveAttribute("aria-selected", "true")
  })

  it("resolves an unrecognized section value to the results", async () => {
    setup({ section: "bogus" })
    expect(await screen.findByTestId("board-view")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Results" })).toHaveAttribute("aria-selected", "true")
  })

  it("renders the boundary's error with the server's detail when the network read fails", async () => {
    http.route("/api/v1/projects/p1/networks/detail", { detail: "Store offline" }, 500)
    setup()
    expect(await screen.findByText(/store offline/i)).toBeInTheDocument()
    expect(screen.queryByTestId("board-view")).not.toBeInTheDocument()
  })

  it("shows the spinner while an opened network converts, then the page", async () => {
    let state: "available" | "converting" | "ready" = "available"
    const entry = () => ({
      ...NETWORK_ENTRY,
      path: NETWORK_ID,
      state,
      version: state === "ready" ? "v1" : null,
    })
    http.route("/api/v1/projects/p1/networks", () => ({ data: [entry()] }))
    http.route("/api/v1/projects/p1/networks/detail", () => {
      if (state === "available") state = "converting"
      return { ...entry(), effective_role: "owner" }
    })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    setup()
    expect(await screen.findByText("Converting…")).toBeInTheDocument()
    expect(screen.queryByRole("tab", { name: "Results" })).not.toBeInTheDocument()

    state = "ready"
    await act(() => vi.advanceTimersByTimeAsync(2000))
    expect(await screen.findByTestId("board-view")).toBeInTheDocument()
    expect(screen.queryByText("Converting…")).not.toBeInTheDocument()
  })

  it("shows the stored error of a network that failed to convert", async () => {
    const entry = {
      ...NETWORK_ENTRY,
      path: NETWORK_ID,
      state: "failed" as const,
      version: null,
      error: "Not a PyPSA network",
    }
    http.route("/api/v1/projects/p1/networks", { data: [entry] })
    http.route("/api/v1/projects/p1/networks/detail", { ...entry, effective_role: "owner" })
    setup()
    expect(await screen.findByText("Not a PyPSA network")).toBeInTheDocument()
    expect(screen.queryByRole("tab", { name: "Results" })).not.toBeInTheDocument()
  })

  it("stops asking and says not found once a converting network is removed", async () => {
    const entry = {
      ...NETWORK_ENTRY,
      path: NETWORK_ID,
      state: "converting" as const,
      version: null,
    }
    http.route("/api/v1/projects/p1/networks", { data: [entry] })
    http.route("/api/v1/projects/p1/networks/detail", { ...entry, effective_role: "owner" })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    setup()
    expect(await screen.findByText("Converting…")).toBeInTheDocument()

    const asks = () => http.requests.filter((r) => r.path.endsWith("/detail")).length
    http.route("/api/v1/projects/p1/networks/detail", { detail: "Network not found" }, 404)
    await act(() => vi.advanceTimersByTimeAsync(2000))
    await waitFor(() => expect(screen.queryByText("Converting…")).not.toBeInTheDocument())
    expect(screen.getByText(/not found/i)).toBeInTheDocument()
    const settled = asks()
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(asks()).toBe(settled)
  })

  it("asks again on retry while another observer keeps the refused read cached", async () => {
    const entry = {
      ...NETWORK_ENTRY,
      path: NETWORK_ID,
      state: "converting" as const,
      version: null,
    }
    http.route("/api/v1/projects/p1/networks", { data: [entry] })
    http.route("/api/v1/projects/p1/networks/detail", { ...entry, effective_role: "owner" })
    // Stands in for the owner check, which reads the same detail above the content.
    function Owner() {
      useNetworkDetail("p1", NETWORK_ID, { throwOnError: false })
      return null
    }
    vi.useFakeTimers({ shouldAdvanceTime: true })
    seedTabs([DESC], { fields: {}, scratch: {} })
    renderApp(
      <>
        <Owner />
        <Harness />
      </>,
      { stub: http },
    )
    expect(await screen.findByText("Converting…")).toBeInTheDocument()

    http.route("/api/v1/projects/p1/networks/detail", { detail: "Access denied" }, 403)
    await act(() => vi.advanceTimersByTimeAsync(2000))
    expect(await screen.findByText(/access denied/i)).toBeInTheDocument()

    const ready = { ...NETWORK_ENTRY, path: NETWORK_ID }
    http.route("/api/v1/projects/p1/networks", { data: [ready] })
    http.route("/api/v1/projects/p1/networks/detail", { ...ready, effective_role: "owner" })
    await userEvent.click(screen.getByRole("button", { name: /retry|try again/i }))
    expect(await screen.findByTestId("board-view")).toBeInTheDocument()
    expect(screen.queryByText(/access denied/i)).not.toBeInTheDocument()
  })
})
