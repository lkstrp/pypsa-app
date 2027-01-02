/** `ChatChart` in isolation, a `chart` part's pinned address drawn with its pill actions. */
import { reportDoc, resolvedChart, versionInfo } from "@/test/fixtures/documents"
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { ReactNode } from "react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { fixture, networkDefinition } from "@/test/fixtures/charts/test-fixtures"
import type {
  ChartDefinition,
  ChartPart,
  ChartRenderResponse,
  DocumentUse,
  DocumentResponse,
  ResolvedChart,
} from "@/lib/api/types"
import {
  EMPTY_CONTENTS,
  PROJECT,
  renderApp,
  routeProject,
  stubClipboard,
  stubFetch,
  toasts,
} from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import {
  agentKeys,
  chartKeys,
  invalidateUndoneTurn,
  useDeleteDocument,
  useSessionView,
} from "@/lib/api/queries"
import { focusedRef, refOf, useLayoutStore } from "@/workspace"
import { useActiveSessions } from "./sessions"
import { ChatProjectContext, ChatSessionContext } from "./chat-project"
import { ChatChart } from "./ChatChart"

const setOption = vi.fn()
const init = vi.fn(() => ({
  setOption,
  dispose: vi.fn(),
  getWidth: () => 0,
  getHeight: () => 0,
  resize: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  getDom: vi.fn(),
}))
vi.mock("echarts", () => ({ init, registerMap: vi.fn() }))

let restoreClipboard: (() => void) | undefined

afterEach(() => {
  vi.clearAllMocks()
  vi.unstubAllGlobals()
  restoreClipboard?.()
  restoreClipboard = undefined
})

const PROJECT_ID = "44444444-4444-4444-8444-444444444444"
const PROJECT_RECORD = { ...PROJECT, id: PROJECT_ID }
const NET = "results/networks/base.record"
const DEFINITION: ChartDefinition = networkDefinition("statistics.bar", [NET])
const CHART_ID = "4f0c2a1e-9b7d-4c3a-8e21-5a6b7c8d9e0f"
const DIRECTIVE = `::chart{address="chart:${CHART_ID}"}`
const KEEP_PATH = `/api/v1/projects/${PROJECT_ID}/documents/${CHART_ID}/keep`
const BY_ADDRESS_PATH = `/api/v1/projects/${PROJECT_ID}/charts/by-address`

const PART: ChartPart = {
  type: "chart",
  project_id: PROJECT_ID,
  address: `chart:${CHART_ID}@1`,
  title: "Capacity by carrier",
}

const RESOLVED = resolvedChart({
  address: `chart:${CHART_ID}`,
  document_id: CHART_ID,
  version: 1,
  newest: 2,
  pinned: true,
  listed: false,
  definition: DEFINITION,
})

const KEPT: DocumentResponse = {
  id: CHART_ID,
  kind: "chart",
  address: `chart:${CHART_ID}`,
  name: "Capacity by carrier",
  slug: null,
  listed: true,
  project_id: PROJECT_ID,
  effective_role: "owner",
  created_at: "2026-08-04T10:00:00Z",
  updated_at: "2026-08-04T10:00:00Z",
  body: { definition: DEFINITION, caption: null },
  version: versionInfo(1),
}

const RENDERED: ChartRenderResponse = {
  ...fixture("statistics.bar"),
  definition: DEFINITION,
  networks: [{ id: NET, name: "Base case" }],
  title: "Capacity by carrier",
}

function mount(
  rendered: ChartRenderResponse = RENDERED,
  resolved: ResolvedChart = RESOLVED,
  beside?: ReactNode,
  newest = resolved.newest,
) {
  const http = stubFetch()
  http.route("/api/v1/charts/render", rendered)
  http.route(BY_ADDRESS_PATH, (req: { url: string }) =>
    new URL(req.url).searchParams.get("address") === PART.address
      ? resolved
      : {
          ...resolved,
          version: newest,
          newest,
          definition: networkDefinition("statistics.bar", ["later.record"]),
        },
  )
  http.route(KEEP_PATH, KEPT)
  routeProject(http, PROJECT_RECORD)
  const view = renderApp(
    <ChatProjectContext.Provider value={PROJECT_ID}>
      <ChatSessionContext.Provider value="s1">
        <ChatChart part={PART} />
      </ChatSessionContext.Provider>
      {beside}
    </ChatProjectContext.Provider>,
    { stub: http },
  )
  return { ...view, http }
}

describe("ChatChart open as tab", () => {
  it("opens the chart's item tab, not the pinned version", async () => {
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    useLayoutStore.getState().setActiveProject(PROJECT_ID)
    mount()

    await userEvent.click(await screen.findByRole("button", { name: "Open as tab" }))

    expect(focusedRef(useLayoutStore.getState())).toEqual(
      refOf({ kind: "chart", projectId: PROJECT_ID, id: CHART_ID }),
    )
  })
})

describe("ChatChart adjust action", () => {
  const USES_PATH = `/api/v1/projects/${PROJECT_ID}/uses`
  const ON_A_BOARD: DocumentUse = {
    holder: "board",
    address: "network:a/b.nc#results/capacity",
    title: "base",
    pinned: false,
    session_id: null,
  }

  async function adjust(choice?: string) {
    useActiveSessions.setState({ pendingMessage: {} })
    const { http } = mount()
    http.route(USES_PATH, [ON_A_BOARD])
    await userEvent.click(await screen.findByRole("button", { name: "Adjust in chat" }))
    if (choice) await userEvent.click(await screen.findByRole("button", { name: choice }))
    await userEvent.type(screen.getByLabelText("What to change"), "group by carrier")
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled())
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    const uses = http.requests.find((r) => r.path === USES_PATH)
    return {
      sent: useActiveSessions.getState().pendingMessage[PROJECT_ID],
      asked: Object.fromEntries(new URL(uses!.url).searchParams),
    }
  }

  it("names the part's address and leaves its own chat out of the uses", async () => {
    const { sent, asked } = await adjust()

    expect(sent).toBe(
      `Adjust the chart "Capacity by carrier" (chart chart:${CHART_ID}@1): group by carrier`,
    )
    expect(asked).toEqual({ address: `chart:${CHART_ID}@1`, session_id: "s1" })
  })

  it("names the pinned address as the place for a change only here", async () => {
    const { sent } = await adjust("Change only here")

    expect(sent).toBe(
      `Adjust the chart "Capacity by carrier" (chart chart:${CHART_ID}@1, scope chart:${CHART_ID}@1): group by carrier`,
    )
  })
})

describe("ChatChart adjust of an older version", () => {
  it.each([
    ["listed", true],
    ["unlisted", false],
  ])("offers only here for a %s chart: %s", async (_, listed) => {
    const { http } = mount(RENDERED, { ...RESOLVED, listed })
    http.route(`/api/v1/projects/${PROJECT_ID}/uses`, [])

    await userEvent.click(await screen.findByRole("button", { name: "Adjust in chat" }))
    await userEvent.type(screen.getByLabelText("What to change"), "x")
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled())

    expect(screen.queryAllByRole("button", { name: "Change only here" })).toHaveLength(
      listed ? 1 : 0,
    )
  })
})

describe("ChatChart keep", () => {
  it("keeps an unlisted chart and then says so", async () => {
    const { http } = mount()

    await userEvent.click(await screen.findByRole("button", { name: "Keep chart" }))

    expect(await screen.findByText("Kept")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Keep chart" })).not.toBeInTheDocument()
    expect(http.requests.filter((r) => r.path === KEEP_PATH).map((r) => r.method)).toEqual(["POST"])
  })

  it("offers no Keep for a listed chart", async () => {
    mount(RENDERED, { ...RESOLVED, listed: true })

    expect(await screen.findByText("Kept")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Keep chart" })).not.toBeInTheDocument()
  })
})

describe("ChatChart after the chart's listing changes elsewhere", () => {
  it.each(["documents", "boards"] as const)(
    "says Kept once a turn's %s write lists the drawn chart",
    async (resource) => {
      ScriptedEventSource.reset()
      vi.stubGlobal("EventSource", ScriptedEventSource)
      function Turn() {
        useSessionView("s1", PROJECT_ID)
        return null
      }
      const { http } = mount(RENDERED, RESOLVED, <Turn />)
      http.route("/api/v1/agent/sessions/s1", () => ({ id: "s1", seq: "0", messages: [] }))
      await screen.findByRole("button", { name: "Keep chart" })
      http.route(BY_ADDRESS_PATH, { ...RESOLVED, listed: true })

      act(() =>
        ScriptedEventSource.instances[0].emit({
          event: "tool-result",
          message_id: "m1",
          id: "t1",
          summary: "ok",
          touched: [resource],
        }),
      )

      expect(await screen.findByText("Kept")).toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "Keep chart" })).not.toBeInTheDocument()
    },
  )

  it.each(["create_chart", "create_table"])("does not reread after %s", async (name) => {
    ScriptedEventSource.reset()
    vi.stubGlobal("EventSource", ScriptedEventSource)
    function Turn() {
      useSessionView("s1", PROJECT_ID)
      return null
    }
    const { http, client } = mount(RENDERED, RESOLVED, <Turn />)
    const call = { type: "tool-call", id: "t1", name }
    const row = { id: "m1", parts_seq: "0", parts: { version: 1, parts: [call] } }
    http.route("/api/v1/agent/sessions/s1", () => ({ id: "s1", seq: "0", messages: [row] }))
    await screen.findByRole("button", { name: "Keep chart" })
    await waitFor(() => expect(client.getQueryData(agentKeys.session("s1"))).toBeDefined())
    await waitFor(() => expect(client.isFetching()).toBe(0))
    // Only the unpinned read follows document writes.
    const reads = () =>
      http.requests.filter(
        (r) =>
          r.path === BY_ADDRESS_PATH && new URL(r.url).searchParams.get("address") === PART.address,
      )
    const before = reads().length

    act(() =>
      ScriptedEventSource.instances[0].emit({
        event: "tool-result",
        message_id: "m1",
        id: "t1",
        summary: "drawn",
        touched: ["documents"],
      }),
    )

    await waitFor(() =>
      expect(client.getQueryData(agentKeys.session("s1"))).toMatchObject({
        messages: [{ parts: { parts: [{ summary: "drawn" }] } }],
      }),
    )
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(reads()).toHaveLength(before)
  })

  it("offers Keep again once an undo unlists the chart", async () => {
    const { http, client } = mount(RENDERED, { ...RESOLVED, listed: true })
    await screen.findByText("Kept")
    http.route(BY_ADDRESS_PATH, RESOLVED)

    act(() => invalidateUndoneTurn(client, { sessionId: "s1", projectId: PROJECT_ID }))

    expect(await screen.findByRole("button", { name: "Keep chart" })).toBeInTheDocument()
    expect(screen.queryByText("Kept")).not.toBeInTheDocument()
  })
})

describe("ChatChart after a failed reread", () => {
  it("keeps the drawn chart without an error", async () => {
    const { http, client } = mount()
    await screen.findByRole("button", { name: "Keep chart" })
    http.route(BY_ADDRESS_PATH, { detail: "Server unavailable" }, 500)

    act(() => invalidateUndoneTurn(client, { sessionId: "s1", projectId: PROJECT_ID }))

    await waitFor(() =>
      expect(
        client.getQueryCache().findAll({ queryKey: chartKeys.resolved() })[0].state.status,
      ).toBe("error"),
    )
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(screen.queryByText("Server unavailable")).not.toBeInTheDocument()
  })
})

describe("ChatChart of a network being converted", () => {
  it("says so instead of failing", async () => {
    const { http } = mount()
    http.route(BY_ADDRESS_PATH, { state: "converting", path: NET, detail: "Being prepared." }, 409)

    expect(await screen.findByText(`${NET} is being converted`)).toBeInTheDocument()
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })
})

describe("ChatChart of a deleted chart", () => {
  it("shows the missing figure with no Remove", async () => {
    const { http } = mount()
    http.route(BY_ADDRESS_PATH, { detail: "Document not found" }, 404)

    expect(await screen.findByText("Missing figure")).toBeInTheDocument()
    expect(screen.getByText("Document not found")).toBeInTheDocument()
    expect(screen.queryByRole("button")).not.toBeInTheDocument()
  })

  it("turns a drawn card into the missing figure once the chart is deleted here", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)
    http.route(BY_ADDRESS_PATH, RESOLVED)
    http.route(`/api/v1/projects/${PROJECT_ID}/documents/${CHART_ID}`, null, 204)
    routeProject(http, PROJECT_RECORD)
    function Delete() {
      const remove = useDeleteDocument()
      const target = { projectId: PROJECT_ID, id: CHART_ID, kind: "chart" as const }
      return <button onClick={() => remove.mutate(target)}>Delete elsewhere</button>
    }
    renderApp(
      <>
        <ChatChart part={PART} />
        <Delete />
      </>,
      { stub: http },
    )
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    http.route(BY_ADDRESS_PATH, { detail: "Document not found" }, 404)

    await userEvent.click(screen.getByRole("button", { name: "Delete elsewhere" }))

    expect(await screen.findByText("Missing figure")).toBeInTheDocument()
  })
})

describe("ChatChart", () => {
  it("renders a geo chart inline with no map actions", async () => {
    const grid = { ...fixture("grid.cells"), definition: DEFINITION }
    mount(grid)
    await screen.findByRole("button", { name: "Fullscreen" })
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(screen.queryByRole("button", { name: "Open on map" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add to map" })).not.toBeInTheDocument()
  })

  it("renders the part's title and draws the chart with no card", async () => {
    const { container } = mount()

    expect(screen.getByText("Capacity by carrier")).toBeInTheDocument()
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(container.querySelector('[data-slot="card"]')).not.toBeInTheDocument()
  })

  it("gives the pill its own room beside the title instead of floating over it", async () => {
    mount()

    const title = screen.getByText("Capacity by carrier")
    const fullscreen = await screen.findByRole("button", { name: "Fullscreen" })

    expect(title.parentElement).toContainElement(fullscreen)
  })

  it("draws the version the part's address pins, after a later save", async () => {
    const { http } = mount()
    await waitFor(() => expect(setOption).toHaveBeenCalled())

    expect(http.requests.find((r) => r.path === "/api/v1/charts/render")?.body).toEqual({
      project_id: PROJECT_ID,
      definition: DEFINITION,
    })
  })

  it("exposes Download PNG, CSV, Fullscreen and Copy directive, no Delete", async () => {
    mount()
    await waitFor(() => expect(setOption).toHaveBeenCalled())

    expect(screen.getByRole("button", { name: "Download PNG" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Download CSV" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Fullscreen" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Copy directive" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument()
    expect(await screen.findByRole("button", { name: "Add to report" })).toBeInTheDocument()
  })

  it.each([
    ["the newest version unpinned, so a report shows later changes", 1, DIRECTIVE],
    ["an older version pinned", 2, `::chart{address="chart:${CHART_ID}@1"}`],
  ])("copies a directive citing %s", async (_, newest, line) => {
    const user = userEvent.setup()
    mount(RENDERED, { ...RESOLVED, newest: 1 }, undefined, newest)
    const copy = await screen.findByRole("button", { name: "Copy directive" })
    const { writeText, restore } = stubClipboard()
    restoreClipboard = restore

    await user.click(copy)

    expect(writeText).toHaveBeenCalledWith(line)
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument()
  })

  it("posts the citing directive to the chosen report, which keeps the chart", async () => {
    const user = userEvent.setup()
    const REPORT_ID = "55555555-5555-4555-8555-555555555555"
    const { http } = mount()
    routeProject(http, PROJECT_RECORD, {
      contents: {
        ...EMPTY_CONTENTS,
        reports: [
          {
            id: REPORT_ID,
            name: "Overview",
            slug: "overview",
            network_paths: [],
            created_at: "2026-08-04T10:00:00Z",
            updated_at: "2026-08-04T10:00:00Z",
          },
        ],
      },
    })
    let cited = false
    http.route(BY_ADDRESS_PATH, () => ({ ...RESOLVED, newest: 1, listed: cited }))
    http.route(
      `/api/v1/projects/${PROJECT_ID}/documents/${REPORT_ID}`,
      (req: { method: string }) => {
        cited ||= req.method === "PUT"
        return reportDoc({
          id: REPORT_ID,
          name: "Overview",
          slug: "overview",
          project_id: PROJECT_ID,
          markdown: req.method === "PUT" ? DIRECTIVE : "",
          version: req.method === "PUT" ? 2 : 1,
        })
      },
    )
    await user.click(await screen.findByRole("button", { name: "Add to report" }))
    await user.click(await screen.findByRole("menuitem", { name: "Overview" }))

    await waitFor(() =>
      expect(toasts()).toEqual([{ kind: "success", message: "Added to Overview", action: "Open" }]),
    )
    expect(http.requests.find((r) => r.method === "PUT")?.body).toMatchObject({
      kind: "report",
      body: { markdown: DIRECTIVE },
    })
    expect(screen.queryByRole("button", { name: "Keep chart" })).not.toBeInTheDocument()
    expect(screen.getByText("Kept")).toBeInTheDocument()
  })
})
