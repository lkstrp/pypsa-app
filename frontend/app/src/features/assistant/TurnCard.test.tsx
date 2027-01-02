/** The turn card as the thread renders it. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { documentKeys } from "@/lib/api/queries"
import type { ChangeCardPart, ChartRefPart, MessagePart } from "@/lib/api/types"
import { mapDoc, reportDoc } from "@/test/fixtures/documents"
import {
  ME,
  LIST_META,
  PROJECT,
  RUN,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { bindUser } from "@/lib/user-storage"
import { useHighlight } from "@/workspace/highlight"
import {
  activeSlice,
  focusedRef,
  noteKeptTabs,
  openTab,
  refOf,
  tabHref,
  useLayoutStore,
} from "@/workspace"
import { TURNS_KEY } from "@/workspace/assistant-layout/controller"
import { refKey } from "@/workspace/layout/model"
import { ChatMessage } from "./ChatMessage"
import { ChatProjectContext } from "./chat-project"
import type { TurnView } from "./turn"

vi.mock("echarts", () => ({
  init: vi.fn(() => ({
    setOption: vi.fn(),
    dispose: vi.fn(),
    resize: vi.fn(),
    dispatchAction: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
    getDom: vi.fn(),
  })),
}))

let http: FetchStub
beforeEach(() => {
  localStorage.clear()
  bindUser(ME.id)
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  useLayoutStore.getState().setActiveProject("p1")
  useHighlight.setState({ key: null })
  http = stubFetch()
  http.route("/api/v1/projects/p1", PROJECT, 200)
  http.route("/api/v1/projects/p1/networks", { data: [] }, 200)
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
  http.route("/api/v1/projects/p1/documents/rep1", REPORT, 200)
  http.route("/api/v1/projects/p1/documents/c1", {}, 200)
  http.route("/api/v1/projects/p1/documents/c2", {}, 200)
  http.route("/api/v1/projects/p1/documents/rep2", { ...REPORT, id: "rep2" }, 200)
})
afterEach(() => vi.unstubAllGlobals())

const REPORT = reportDoc({ id: "rep1", name: "Summary" })

const CARD: ChangeCardPart = {
  type: "change-card",
  commit: "aaa",
  parent: "bbb",
  restorable: true,
  undoable: true,
  tabs: [],
  runs: [],
  documents: [],
  study_steps: [],
  live: false,
  files: [],
}

const FILES: ChangeCardPart["files"] = [
  { path: "config.yaml", status: "modified", additions: 2, deletions: 1 },
  { path: "data/costs.csv", status: "added", additions: 5, deletions: null },
]

const UNDONE: NonNullable<ChangeCardPart["undone"]> = {
  stopped_runs: [],
  kept_runs: [],
  kept_documents: [],
  deleted_documents: [],
  kept_files: [],
  study_steps: [],
  restored_files: 0,
}

const card = (over: Partial<ChangeCardPart> = {}): ChangeCardPart => ({ ...CARD, ...over })

const CHART: ChartRefPart = {
  type: "chart-ref",
  project_id: "p1",
  address: { surface: "network:results/networks/base.record", section: "results", item: "e1" },
  title: "Capacity",
  gist: "What is built",
}
const chartDoc = (
  document_id: string,
  action: ChangeCardPart["documents"][number]["action"],
): ChangeCardPart["documents"][number] => ({
  document_id,
  kind: "chart",
  title: "Capacity",
  action,
})
const NET = { kind: "network", projectId: "p1", path: "results/networks/base.record" } as const
const RUN_TAB = { kind: "run", projectId: "p1", runId: "r1" } as const
const REPORT_TAB = { kind: "report", projectId: "p1", reportId: "rep1" } as const

const runRoute = (id: string, status: string) =>
  http.route(`/api/v1/runs/${id}`, { ...RUN, id, status }, 200)

function renderTurn(
  parts: MessagePart[],
  { isLast = true, view = {} }: { isLast?: boolean; view?: Partial<TurnView> } = {},
) {
  const turn: TurnView = {
    id: "m1",
    sessionId: "s1",
    role: "assistant",
    status: "complete",
    parts,
    ...view,
  }
  return renderApp(
    <ChatProjectContext.Provider value="p1">
      <ChatMessage view={turn} isLast={isLast} />
    </ChatProjectContext.Provider>,
    { stub: http },
  )
}

const rows = () => screen.queryAllByTestId("turn-row")
const row = (name: string | RegExp) => {
  const found = rows().find((r) =>
    typeof name === "string" ? r.textContent?.includes(name) : name.test(r.textContent ?? ""),
  )
  if (!found) throw new Error(`no row ${name}`)
  return found
}
const footer = () => screen.queryByTestId("turn-footer")
const undoButton = () => screen.queryByRole("button", { name: "Undo turn" })
const fieldsOf = (d: Parameters<typeof refOf>[0]) =>
  activeSlice(useLayoutStore.getState())?.viewState[refKey(refOf(d))]?.fields
const focused = () => focusedRef(useLayoutStore.getState())

describe("turn card rows", () => {
  it("orders charts, documents, tabs, runs and files, with no tab for a listed report or run", () => {
    runRoute("r1", "COMPLETED")
    renderTurn([
      card({
        files: FILES,
        runs: [{ run_id: "r1", name: "solve" }],
        documents: [{ document_id: "rep1", kind: "report", title: "Summary", action: "edited" }],
        tabs: [
          { kind: "report", id: "rep1", action: "opened" },
          { kind: "run", id: "r1", action: "opened" },
          { kind: "inputs", id: "test", action: "switched" },
        ],
      }),
      { type: "document-ref", document_id: "rep1", kind: "report", name: "Summary", version: 1 },
      { type: "document-ref", document_id: "rep2", kind: "report", name: "Notes", version: 1 },
      CHART,
    ])
    expect(screen.getAllByTestId("turn-card")).toHaveLength(1)
    const texts = rows().map((r) => r.textContent)
    expect(texts).toHaveLength(6)
    expect(texts[0]).toMatch(/Chart.*Capacity/)
    expect(texts[1]).toMatch(/Report.*Summary.*edited/)
    expect(texts[2]).toMatch(/Report.*Notes/)
    // The renderer leads this tab's name with its kind, which the row says once.
    expect(texts[3]).toMatch(/^Inputstest.*switched/)
    expect(texts[4]).toMatch(/Run.*solve/)
    expect(texts[5]).toMatch(/Files.*2 changed.*\+7.*-1/)
  })

  it("shows a chart placed twice at one address once, by its last title", () => {
    renderTurn([CHART, { ...CHART, title: "Capacity by carrier" }])
    expect(rows()).toHaveLength(1)
    expect(row("Capacity by carrier")).toBeInTheDocument()
  })

  it("keeps a tab name that only holds its kind further in", async () => {
    http.route("/api/v1/projects/p1/documents/m1", mapDoc({ name: "Grid Map · 2030" }), 200)
    renderTurn([card({ tabs: [{ kind: "map", id: "m1", action: "opened" }] })])
    expect(await screen.findByText("Grid Map · 2030")).toBeInTheDocument()
  })

  it("renders no card for a turn that made and changed nothing", () => {
    renderTurn([{ type: "text", text: "Nothing to do." }, card({ study_steps: [] })])
    expect(screen.queryByTestId("turn-card")).not.toBeInTheDocument()
  })

  it("shows a chart link alone as a card without a footer", () => {
    renderTurn([CHART])
    expect(row("Capacity")).toBeInTheDocument()
    expect(footer()).not.toBeInTheDocument()
  })

  it("lists a placed chart's document once, on the figure's row", () => {
    renderTurn([
      { ...CHART, document_id: "c1" },
      { type: "document-ref", document_id: "c1", kind: "chart", name: "Capacity", version: 1 },
      card({ documents: [chartDoc("c1", "created")] }),
    ])
    expect(rows()).toHaveLength(1)
    expect(row("Capacity")).toHaveTextContent("created")
    expect(row("Capacity")).toHaveAttribute(
      "href",
      tabHref(NET, { section: "results", item: "e1" }),
    )
  })

  it("lists a saved map as a link in place of its tab, and a chart on no figure by its item tab", () => {
    http.route("/api/v1/projects/p1/documents/m1", mapDoc({ name: "Grid" }), 200)
    renderTurn([
      card({
        documents: [
          { document_id: "m1", kind: "map", title: "Grid", action: "edited" },
          chartDoc("c1", "edited"),
        ],
        tabs: [{ kind: "map", id: "m1", action: "opened" }],
      }),
    ])
    expect(rows()).toHaveLength(2)
    expect(row("Grid")).toHaveAttribute(
      "href",
      tabHref({ kind: "map", projectId: "p1", mapId: "m1" }),
    )
    expect(row("Capacity")).toHaveTextContent(/^Chart.*edited$/)
    expect(row("Capacity")).toHaveAttribute(
      "href",
      tabHref({ kind: "chart", projectId: "p1", id: "c1" }),
    )
  })

  it.each(["chart", "table"] as const)(
    "opens a changed %s's item tab beside what is read",
    async (kind) => {
      const width = window.innerWidth
      Object.assign(window, { innerWidth: 1440 })
      openTab(NET)
      renderTurn([
        card({ documents: [{ document_id: "c1", kind, title: "Capacity", action: "edited" }] }),
      ])

      await userEvent.click(row("Capacity"))

      const { groups } = activeSlice(useLayoutStore.getState())!.history.present
      expect(groups.map((g) => g.tabs.map((t) => t.ref))).toEqual([
        [refOf(NET)],
        [refOf({ kind, projectId: "p1", id: "c1" })],
      ])
      Object.assign(window, { innerWidth: width })
    },
  )

  it("keeps an inline chart out of the rows", () => {
    http.route("/api/v1/projects/p1/contents", { detail: "no" }, 404)
    http.route("/api/v1/projects/p1/charts/by-address", () => new Promise(() => {}))
    renderTurn([
      {
        type: "chart",
        project_id: "p1",
        title: "Capacity",
        address: "chart:4f0c2a1e-9b7d-4c3a-8e21-5a6b7c8d9e0f@1",
      },
      card({ files: FILES }),
    ])
    expect(rows()).toHaveLength(1)
  })

  it("renders nothing for a layout part", () => {
    renderTurn([
      {
        type: "layout",
        layout: { type: "pane", tabs: [], active: 0 },
        adds: [],
      },
    ])
    expect(screen.queryByTestId("turn-card")).not.toBeInTheDocument()
  })

  it("unfolds the files row to one line per path with its counts", async () => {
    const files = Array.from({ length: 8 }, (_, i) => ({
      path: `rules/r${i}.smk`,
      status: "modified" as const,
      additions: 1,
      deletions: 2,
    }))
    renderTurn([card({ files })])
    expect(screen.queryByText("rules/r0.smk")).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: /8 changed/ }))
    for (const f of files) expect(screen.getByText(f.path)).toBeInTheDocument()
    expect(screen.getByText("rules/r7.smk").parentElement).toHaveTextContent("+1 -2")
  })
})

describe("opening a row", () => {
  it("links a chart to its figure and shows it on a plain click", async () => {
    renderTurn([CHART])
    const link = screen.getByRole("link")
    expect(link).toHaveAttribute("href", tabHref(NET, { section: "results", item: "e1" }))
    expect(link).toHaveTextContent("Open in Results")
    await userEvent.click(link)
    expect(focused()).toEqual(refOf(NET))
    expect(fieldsOf(NET)).toEqual({ item: "e1" })
  })

  it("links a compare chart to the run tab and an inputs chart to Inputs", () => {
    renderTurn([
      { ...CHART, address: { surface: "run:r1", section: "compare", item: "e1" } },
      { ...CHART, address: { surface: "inputs:test", section: "inputs", item: "e1" } },
    ])
    const [compare, inputs] = screen.getAllByRole("link")
    expect(compare).toHaveAttribute("href", tabHref(RUN_TAB, { section: "compare", item: "e1" }))
    expect(inputs).toHaveAttribute(
      "href",
      tabHref({ kind: "inputs", projectId: "p1", run: "test" }, { section: "inputs", item: "e1" }),
    )
    expect(inputs).toHaveTextContent("Open in Inputs")
  })

  it("follows a chart's link when it is of another project", async () => {
    renderTurn([{ ...CHART, project_id: "p2" }])
    await userEvent.click(screen.getByRole("link"))
    expect(focused()).not.toEqual(refOf(NET))
  })

  it("leaves a modifier click on a chart to the browser", async () => {
    renderTurn([CHART])
    const user = userEvent.setup()
    await user.keyboard("{Meta>}")
    await user.click(screen.getByRole("link"))
    expect(focused()).not.toEqual(refOf(NET))
  })

  it("marks the chart's tab on hover and focus, and clears it", async () => {
    const view = renderTurn([CHART])
    const link = screen.getByRole("link")
    await userEvent.hover(link)
    expect(useHighlight.getState().key).toBe("network:results/networks/base.record")
    await userEvent.unhover(link)
    expect(useHighlight.getState().key).toBeNull()
    link.focus()
    expect(useHighlight.getState().key).toBe("network:results/networks/base.record")
    link.blur()
    expect(useHighlight.getState().key).toBeNull()
    await userEvent.hover(link)
    view.unmount()
    expect(useHighlight.getState().key).toBeNull()
  })

  it("opens the report, the tab and the run", async () => {
    runRoute("r1", "COMPLETED")
    renderTurn([
      card({
        runs: [{ run_id: "r1", name: "solve" }],
        documents: [{ document_id: "rep1", kind: "report", title: "Summary", action: "created" }],
        tabs: [{ kind: "network", id: NET.path, action: "opened" }],
      }),
    ])
    await userEvent.click(row("Summary"))
    expect(focused()).toEqual(refOf(REPORT_TAB))
    await userEvent.click(row("opened"))
    expect(focused()).toEqual(refOf(NET))
    await within(row("solve")).findByText("Completed")
    await userEvent.click(row("solve"))
    expect(focused()).toEqual(refOf(RUN_TAB))
  })

  it("names both halves of a compare tab and opens it", async () => {
    const id = `network:${encodeURIComponent(NET.path)}|inputs:test`
    renderTurn([card({ tabs: [{ kind: "compare", id, action: "opened" }] })])
    expect(row("Compare")).toHaveTextContent(/^Comparebase, .*test.*opened$/)
    await userEvent.click(row("Compare"))
    const b = { kind: "inputs", projectId: "p1", run: "test" } as const
    expect(focused()).toEqual(refOf({ kind: "compare", projectId: "p1", a: NET, b }))
  })

  it("keeps the kind and no arrow on a tab that does not resolve", async () => {
    http.route("/api/v1/runs/r9", { detail: "Run not found" }, 404)
    renderTurn([
      card({
        tabs: [
          { kind: "compare", id: "a,b", action: "opened" },
          { kind: "run", id: "r9", action: "switched" },
        ],
      }),
    ])
    await waitFor(() => expect(http.requests.some((r) => r.path.endsWith("/r9"))).toBe(true))
    expect(row("Compare")).toHaveTextContent("opened")
    expect(row("Run")).toHaveTextContent("switched")
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  it("shows the run's live status, and 'unavailable' without a link when it is gone", async () => {
    runRoute("r1", "RUNNING")
    http.route("/api/v1/runs/r2", { detail: "Run not found" }, 404)
    renderTurn([
      card({
        runs: [
          { run_id: "r1", name: "solve" },
          { run_id: "r2", name: "plot" },
        ],
      }),
    ])
    expect(await within(row("solve")).findByText("Running")).toBeInTheDocument()
    expect(await within(row("plot")).findByText("unavailable")).toBeInTheDocument()
    expect(row("plot")).not.toHaveAttribute("href")
  })
})

describe("turn card footer", () => {
  const documents: ChangeCardPart["documents"] = [
    { document_id: "rep1", kind: "report", title: "Summary", action: "edited" },
  ]
  const four = [...FILES, ...FILES.map((f) => ({ ...f, path: `x/${f.path}` }))]

  it("says what Undo restores and that it stops a live run", async () => {
    runRoute("r1", "RUNNING")
    renderTurn([card({ files: four, documents, runs: [{ run_id: "r1", name: "solve" }] })])
    await within(row("solve")).findByText("Running")
    expect(footer()).toHaveTextContent("Restores 4 files and the report, stops the run.")
    expect(undoButton()).toBeInTheDocument()
  })

  it("leaves out a report that is gone", async () => {
    http.route("/api/v1/projects/p1/documents/rep1", { detail: "Document not found" }, 404)
    renderTurn([card({ files: FILES, documents })])
    await waitFor(() => expect(footer()).toHaveTextContent(/Restores 2 files\.$/))
  })

  it("keeps a report whose read failed for another reason", async () => {
    http.route("/api/v1/projects/p1/documents/rep1", { detail: "boom" }, 500)
    const { client } = renderTurn([card({ files: FILES, documents })])
    await waitFor(() =>
      expect(client.getQueryState(documentKeys.detail("rep1"))?.status).toBe("error"),
    )
    expect(footer()).toHaveTextContent("Restores 2 files and the report.")
    expect(row("Summary")).toHaveTextContent("edited")
    expect(row("Summary")).toHaveAttribute("href", tabHref(REPORT_TAB))
  })

  it("says a finished run stays", async () => {
    runRoute("r1", "COMPLETED")
    renderTurn([card({ files: FILES, runs: [{ run_id: "r1", name: "solve" }] })])
    expect(await screen.findByText("Restores 2 files. Keeps the finished run.")).toBeInTheDocument()
  })

  it("leaves out a run that is gone", async () => {
    http.route("/api/v1/runs/r1", { detail: "Run not found" }, 404)
    renderTurn([card({ files: FILES, runs: [{ run_id: "r1", name: "solve" }] })])
    await waitFor(() => expect(row("solve")).toHaveTextContent("unavailable"))
    expect(footer()).toHaveTextContent(/Restores 2 files\.$/)
  })

  it("counts a run as live while the run list is loading", () => {
    http.route("/api/v1/runs/", () => new Promise(() => {}))
    http.route("/api/v1/runs/r1", () => new Promise(() => {}))
    renderTurn([card({ files: FILES, runs: [{ run_id: "r1", name: "solve" }] })])
    expect(footer()).toHaveTextContent("Restores 2 files, stops the run.")
  })

  it("says the study steps stay", () => {
    renderTurn([card({ files: FILES, study_steps: ["settle_spec"] })])
    expect(footer()).toHaveTextContent("Restores 2 files. Keeps the study steps.")
  })

  it("says what Undo deletes and closes, and what it leaves", () => {
    renderTurn([
      CHART,
      card({
        files: FILES,
        restorable: false,
        documents: [{ document_id: "rep1", kind: "report", title: "Summary", action: "created" }],
        tabs: [{ kind: "inputs", id: "test", action: "opened" }],
      }),
    ])
    expect(footer()).toHaveTextContent(
      "Deletes the new report, closes the tab. Keeps the file edits.",
    )
  })

  it("counts the documents Undo restores and deletes by kind", () => {
    renderTurn([
      { ...CHART, document_id: "c1" },
      card({
        documents: [
          ...documents,
          chartDoc("c1", "created"),
          chartDoc("c2", "edited"),
          { document_id: "rep2", kind: "report", title: "Notes", action: "created" },
        ],
      }),
    ])
    expect(footer()).toHaveTextContent(
      "Restores the report and the chart, deletes the new report and the new chart.",
    )
  })

  it("names a switched section next to what else Undo restores", () => {
    renderTurn([card({ files: FILES, tabs: [{ kind: "inputs", id: "test", action: "switched" }] })])
    expect(footer()).toHaveTextContent("Restores 2 files and the section.")
  })

  it("says a section switch is restored when Undo does nothing else", () => {
    renderTurn([card({ tabs: [{ kind: "inputs", id: "test", action: "switched" }] })])
    expect(footer()).toHaveTextContent("Restores the section.")
  })

  it.each([
    ["on an older turn", { isLast: false }, {}],
    ["on a live card", {}, { live: true }],
    ["on a turn still streaming", { view: { status: "streaming" as const } }, {}],
    ["on a forked copy", {}, { undoable: false }],
  ])("has no footer %s", (_, props, over) => {
    renderTurn([card({ files: FILES, ...over })], props)
    expect(rows()).toHaveLength(1)
    expect(footer()).not.toBeInTheDocument()
  })

  it("names the file that kept the edits out of the history, with nothing to undo", () => {
    renderTurn([card({ uncommitted: "'big.bin' is larger than the 1 MB limit.", undoable: false })])
    expect(screen.getByTestId("turn-card")).toHaveTextContent(
      "File edits not committed'big.bin' is larger than the 1 MB limit.",
    )
    expect(footer()).not.toBeInTheDocument()
  })

  it("says Undo keeps the edits that were not committed", () => {
    renderTurn([
      card({
        uncommitted: "'big.bin' is larger than the 1 MB limit.",
        restorable: false,
        documents: [chartDoc("c1", "created")],
      }),
    ])
    expect(footer()).toHaveTextContent("Deletes the new chart. Keeps the file edits.")
  })

  it("says Undo keeps the uncommitted edits next to the files it restores", () => {
    renderTurn([card({ files: FILES, uncommitted: "'big.bin' is larger than the 1 MB limit." })])
    expect(footer()).toHaveTextContent("Restores 2 files. Keeps the uncommitted edits.")
  })

  it("has no footer for a viewer", async () => {
    http.route("/api/v1/projects/p1", { ...PROJECT, effective_role: "viewer" }, 200)
    renderTurn([card({ files: FILES })])
    await waitFor(() => expect(footer()).not.toBeInTheDocument())
  })

  it("posts Undo once", async () => {
    http.route("/api/v1/agent/sessions/s1/messages/m1/undo", () => new Promise(() => {}), 200)
    renderTurn([card({ files: FILES })])
    const button = screen.getByRole("button", { name: "Undo turn" })
    await userEvent.click(button)
    await userEvent.click(button)
    expect(http.requests.filter((r) => r.method === "POST")).toHaveLength(1)
    expect(button).toBeDisabled()
  })
})

describe("undone turn card", () => {
  it("shows each row's outcome in place of its arrow, to anyone", async () => {
    http.route("/api/v1/projects/p1", { ...PROJECT, effective_role: "viewer" }, 200)
    runRoute("r1", "CANCELLED")
    runRoute("r2", "COMPLETED")
    renderTurn(
      [
        CHART,
        card({
          files: FILES,
          runs: [
            { run_id: "r1", name: "solve" },
            { run_id: "r2", name: "plot" },
          ],
          documents: [
            { document_id: "rep1", kind: "report", title: "Summary", action: "created" },
            { document_id: "rep2", kind: "report", title: "Notes", action: "edited" },
          ],
          tabs: [
            { kind: "network", id: NET.path, action: "opened" },
            { kind: "inputs", id: "test", action: "switched" },
          ],
          study_steps: ["settle_spec"],
          undone: {
            ...UNDONE,
            stopped_runs: ["r1"],
            kept_runs: ["r2"],
            study_steps: ["settle_spec"],
            deleted_documents: ["rep1"],
            restored_files: 2,
          },
        }),
      ],
      { isLast: false },
    )
    expect(row("Capacity")).toHaveTextContent("kept")
    expect(row("Summary")).toHaveTextContent("removed")
    expect(row("Summary")).not.toHaveAttribute("href")
    expect(row("Notes")).toHaveTextContent("restored")
    expect(row("Network")).toHaveTextContent("closed")
    expect(row("Inputs")).toHaveTextContent("restored")
    expect(row("solve")).toHaveTextContent("stopped")
    expect(await within(row("solve")).findByText("Cancelled")).toBeInTheDocument()
    expect(row("plot")).toHaveTextContent("kept")
    expect(row(/Files/)).toHaveTextContent("restored")
    expect(footer()).toHaveTextContent(
      "Turn undone. Stopped the run. Kept the run and the study steps.",
    )
    expect(undoButton()).not.toBeInTheDocument()
  })

  it("shows what Undo did to each placed chart", () => {
    const at = (item: string, document_id: string): ChartRefPart => ({
      ...CHART,
      address: { ...CHART.address, item },
      title: item,
      document_id,
    })
    renderTurn([
      at("made", "c1"),
      at("adjusted", "c2"),
      at("changed since", "c3"),
      card({
        documents: [chartDoc("c1", "created"), chartDoc("c2", "edited"), chartDoc("c3", "edited")],
        undone: { ...UNDONE, deleted_documents: ["c1"], kept_documents: ["c3"] },
      }),
    ])
    expect(row("made")).toHaveTextContent("removed")
    expect(row("made")).not.toHaveAttribute("href")
    expect(row("adjusted")).toHaveTextContent("restored")
    expect(row("changed since")).toHaveTextContent("kept")
    expect(footer()).toHaveTextContent("Turn undone. Kept the chart.")
  })

  it("says Undo takes a chart the turn only placed off the board", () => {
    const placed = { ...CHART, document_id: "c1" }
    const documents = [chartDoc("c1", "placed")]
    const { unmount } = renderTurn([placed, card({ documents })])
    expect(row("Capacity")).toHaveTextContent("placed")
    expect(footer()).toHaveTextContent("Takes the chart off the board.")
    unmount()

    renderTurn([placed, card({ documents, undone: UNDONE })])
    expect(row("Capacity")).toHaveTextContent("taken off")
    expect(row("Capacity")).not.toHaveAttribute("href")
  })

  it("links a report the turn created that Undo restored to the user's text", () => {
    renderTurn([
      card({
        documents: [{ document_id: "rep1", kind: "report", title: "Summary", action: "created" }],
        undone: UNDONE,
      }),
    ])
    expect(row("Summary")).toHaveTextContent("restored")
    expect(row("Summary")).toHaveAttribute("href", tabHref(REPORT_TAB))
  })

  it("says kept on the tabs Undo left alone, once it recorded them", () => {
    const slot = { ref: refOf(NET), group: 0, mates: [], others: [] }
    const ledger = { applied: 1, opened: [slot], closed: [], activeBefore: [], shownAfter: [] }
    localStorage.setItem(
      `${TURNS_KEY}:${ME.id}`,
      JSON.stringify({ s1: { m1: { ...ledger, sections: [] } } }),
    )
    renderTurn([
      card({
        tabs: [
          { kind: "network", id: NET.path, action: "opened" },
          { kind: "inputs", id: "test", action: "opened" },
        ],
        undone: UNDONE,
      }),
    ])
    expect(row("Network")).toHaveTextContent("closed")

    act(() => {
      noteKeptTabs({ sessionId: "s1", messageId: "m1" }, [refOf(NET)])
      useLayoutStore.setState({})
    })
    expect(row("Network")).toHaveTextContent("kept")
    expect(row("Inputs")).toHaveTextContent("closed")
    expect(footer()).toHaveTextContent("Turn undone. Kept the tab.")
  })

  it("says kept on the tabs still on this stage after an undo in another browser", () => {
    const ledger = { applied: 1, opened: [], closed: [], activeBefore: [], shownAfter: [] }
    localStorage.setItem(
      `${TURNS_KEY}:${ME.id}`,
      JSON.stringify({ s1: { m1: { ...ledger, sections: [] } } }),
    )
    openTab(NET)
    renderTurn([
      card({
        tabs: [
          { kind: "network", id: NET.path, action: "opened" },
          { kind: "inputs", id: "test", action: "opened" },
        ],
        undone: UNDONE,
      }),
    ])
    expect(row("Network")).toHaveTextContent("kept")
    expect(row("Inputs")).toHaveTextContent("closed")
    expect(footer()).toHaveTextContent("Turn undone. Kept the tab.")
  })

  it("says 'unavailable' on a run that was gone before the undo", async () => {
    http.route("/api/v1/runs/r1", { detail: "Run not found" }, 404)
    renderTurn([card({ runs: [{ run_id: "r1", name: "solve" }], undone: UNDONE })])
    // The row loses its link once the run proves gone, so it is looked up again.
    await waitFor(() => expect(row("solve")).toHaveTextContent("unavailable"))
    expect(row("solve")).not.toHaveTextContent("kept")
  })

  it.each([
    ["an undone card", { ...UNDONE, deleted_documents: ["rep1"] }],
    ["a card", undefined],
  ])("says 'unavailable' on %s's edited report that is gone", async (_, undone) => {
    http.route("/api/v1/projects/p1/documents/rep1", { detail: "Document not found" }, 404)
    const documents: ChangeCardPart["documents"] = [
      { document_id: "rep1", kind: "report", title: "Summary", action: "edited" },
    ]
    renderTurn([card({ documents, undone })])
    await waitFor(() => expect(row("Summary")).toHaveTextContent("unavailable"))
    expect(row("Summary")).not.toHaveTextContent("restored")
    expect(row("Summary")).not.toHaveAttribute("href")
  })

  it("says kept on a report and files changed after the turn", async () => {
    renderTurn([
      card({
        files: FILES,
        documents: [{ document_id: "rep1", kind: "report", title: "Summary", action: "created" }],
        undone: {
          ...UNDONE,
          kept_documents: ["rep1"],
          kept_files: ["config.yaml"],
          restored_files: 1,
        },
      }),
    ])
    expect(row("Summary")).toHaveTextContent("kept")
    expect(row("Summary")).toHaveAttribute("href", tabHref(REPORT_TAB))
    expect(row(/Files/)).toHaveTextContent("1 restored, 1 kept")
    await userEvent.click(screen.getByRole("button", { name: /2 changed/ }))
    expect(screen.getByText("config.yaml").parentElement).toHaveTextContent("kept")
    expect(screen.getByText("data/costs.csv").parentElement).toHaveTextContent("restored")
    expect(footer()).toHaveTextContent("Turn undone. Kept the report and 1 file.")
  })

  it("says kept on the files of an undo that restored none", () => {
    renderTurn([card({ files: FILES, undone: UNDONE })])
    expect(row(/Files/)).toHaveTextContent("kept")
    expect(row(/Files/)).not.toHaveTextContent("restored")
  })

  it("counts a kept rename, which names both its paths, as one file", () => {
    const files = [{ path: "b.yaml", status: "renamed", additions: 1, deletions: 1 } as const]
    renderTurn([card({ files, undone: { ...UNDONE, kept_files: ["a.yaml", "b.yaml"] } })])
    expect(row(/Files/)).toHaveTextContent("1 changed")
    expect(footer()).toHaveTextContent("Turn undone. Kept 1 file.")
  })

  it("lists the kept files of a card that never diffed them, as a reaped turn's", async () => {
    renderTurn([
      card({ commit: null, parent: null, undone: { ...UNDONE, kept_files: ["config.yaml"] } }),
    ])
    expect(row(/Files/)).toHaveTextContent("1 changed")
    expect(row(/Files/)).toHaveTextContent("kept")
    await userEvent.click(screen.getByRole("button", { name: /1 changed/ }))
    expect(screen.getByText("config.yaml").parentElement).toHaveTextContent("kept")
  })
})
