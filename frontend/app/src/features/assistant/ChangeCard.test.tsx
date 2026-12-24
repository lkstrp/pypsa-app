/** ChangeCard renders its summary on the shared `EmbedCard` shell, never as a link. */
import { screen } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { ChangeCardPart } from "@/lib/api/types"
import { LIST_META, PROJECT, RUN, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { ChangeCard } from "./ChangeCard"
import { ChatProjectContext } from "./chat-project"

let http: FetchStub
beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/projects/p1", PROJECT, 200)
  http.route("/api/v1/runs/", { data: [], meta: LIST_META })
})
afterEach(() => vi.unstubAllGlobals())

const render = (ui: React.ReactElement) =>
  renderApp(<ChatProjectContext.Provider value="p1">{ui}</ChatProjectContext.Provider>, {
    stub: http,
  })

const PART: ChangeCardPart = {
  type: "change-card",
  from_tree: "aaa",
  to_tree: "bbb",
  restorable: true,
  undoable: true,
  opened: [],
  switched: 0,
  runs: [],
  documents: [],
  study_steps: [],
  live: false,
  files: [{ path: "config.yaml", status: "modified", additions: 2, deletions: 1 }],
}

const SHELL_CLASSES = ["rounded-lg", "border", "border-border", "bg-card"]

describe("ChangeCard", () => {
  it("carries the shell classes on its root", () => {
    const { container } = render(<ChangeCard part={PART} />)
    expect(container.firstElementChild).toHaveClass(...SHELL_CLASSES)
  })

  it("renders its summary without a link", () => {
    render(<ChangeCard part={PART} />)
    expect(screen.getByText("config.yaml")).toBeInTheDocument()
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
  })

  it("heads a live card 'This turn so far' and a final one 'This turn changed'", () => {
    const live = render(<ChangeCard part={{ ...PART, live: true }} />)
    expect(screen.getByTestId("change-card-header")).toHaveTextContent("This turn so far")
    live.unmount()
    render(<ChangeCard part={PART} />)
    expect(screen.getByTestId("change-card-header")).toHaveTextContent("This turn changed")
  })

  it("renders the opened, runs, documents and study sections", async () => {
    http.route("/api/v1/runs/r1", { ...RUN, id: "r1", status: "RUNNING" }, 200)
    render(
      <ChangeCard
        part={{
          ...PART,
          opened: [{ slot: "main", count: 3 }],
          runs: [{ run_id: "r1", name: "solve" }],
          documents: [{ document_id: "rep1", kind: "report", title: "Summary", action: "created" }],
          study_steps: ["Compared scenarios"],
        }}
      />,
    )
    expect(screen.getByText("Opened 3 tabs in main")).toBeInTheDocument()
    expect(screen.getByText("solve")).toBeInTheDocument()
    expect(await screen.findByRole("img", { name: "Running" })).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Summary" })).toBeInTheDocument()
    expect(screen.getByText(/Compared scenarios/)).toBeInTheDocument()
    expect(screen.getByText("config.yaml")).toBeInTheDocument()
  })

  it("shows a section switch alone as a card", () => {
    const one = render(<ChangeCard part={{ ...PART, files: [], switched: 1 }} />)
    expect(screen.getByText("Switched 1 section")).toBeInTheDocument()
    one.unmount()
    render(<ChangeCard part={{ ...PART, files: [], switched: 2 }} />)
    expect(screen.getByText("Switched 2 sections")).toBeInTheDocument()
  })

  it("labels the study steps once each, not as raw tool names", () => {
    render(
      <ChangeCard
        part={{ ...PART, study_steps: ["settle_spec", "settle_spec", "write_bundle", "new_step"] }}
      />,
    )
    expect(
      screen.getByText("Undo keeps the study steps: Settled a spec, Wrote the bundle, New step"),
    ).toBeInTheDocument()
  })

  it("shows the undone state: header, stopped and kept runs, deleted documents", () => {
    http.route("/api/v1/runs/r1", { ...RUN, id: "r1", status: "CANCELLED" }, 200)
    http.route("/api/v1/runs/r2", { ...RUN, id: "r2", status: "COMPLETED" }, 200)
    render(
      <ChangeCard
        part={{
          ...PART,
          runs: [
            { run_id: "r1", name: "solve" },
            { run_id: "r2", name: "plot" },
          ],
          documents: [
            { document_id: "rep1", kind: "report", title: "Summary", action: "created" },
            { document_id: "rep2", kind: "report", title: "Notes", action: "edited" },
          ],
          study_steps: ["Compared scenarios"],
          undone: {
            stopped_runs: ["r1"],
            kept_runs: ["r2"],
            kept_documents: [],
            deleted_documents: ["rep1"],
            kept_files: [],
            study_steps: ["Compared scenarios"],
            restored_files: 1,
          },
        }}
        canUndo
        turn={{ sessionId: "s1", messageId: "m1" }}
      />,
    )
    expect(screen.getByTestId("change-card-header")).toHaveTextContent("Turn undone")
    expect(screen.getByText("stopped")).toBeInTheDocument()
    expect(screen.getByText("kept")).toBeInTheDocument()
    expect(screen.getByText("deleted")).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Summary" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Undo turn" })).not.toBeInTheDocument()
  })

  it("keeps a run row whose run is gone, with a muted placeholder", async () => {
    http.route("/api/v1/runs/r1", { detail: "Run not found" }, 404)
    render(<ChangeCard part={{ ...PART, runs: [{ run_id: "r1", name: "solve" }] }} />)
    expect(await screen.findByText("unavailable")).toBeInTheDocument()
    expect(http.requests.some((r) => r.path.includes("/runs/r1"))).toBe(true)
    expect(screen.getByText("solve")).toBeInTheDocument()
    expect(screen.queryByRole("img")).not.toBeInTheDocument()
  })

  it("shows the run's glyph next to the undo outcome word", async () => {
    http.route("/api/v1/runs/r1", { ...RUN, id: "r1", status: "CANCELLED" }, 200)
    render(
      <ChangeCard
        part={{
          ...PART,
          runs: [{ run_id: "r1", name: "solve" }],
          undone: {
            stopped_runs: ["r1"],
            kept_runs: [],
            kept_documents: [],
            deleted_documents: [],
            kept_files: [],
            study_steps: [],
            restored_files: 0,
          },
        }}
      />,
    )
    expect(await screen.findByRole("img", { name: "Cancelled" })).toBeInTheDocument()
    expect(screen.getByText("stopped")).toBeInTheDocument()
  })

  it("says restored on the file rows of an undone turn that restored files", () => {
    const undone = {
      stopped_runs: [],
      kept_runs: [],
      kept_documents: [],
      deleted_documents: [],
      kept_files: [],
      study_steps: [],
      restored_files: 1,
    }
    const view = render(<ChangeCard part={{ ...PART, undone }} />)
    expect(screen.getByText("restored")).toBeInTheDocument()
    view.unmount()
    render(<ChangeCard part={{ ...PART, undone: { ...undone, restored_files: 0 } }} />)
    expect(screen.queryByText("restored")).not.toBeInTheDocument()
  })

  it("links a live report and does not link a deleted one", () => {
    const documents: ChangeCardPart["documents"] = [
      { document_id: "rep1", kind: "report", title: "Summary", action: "created" },
    ]
    const live = render(<ChangeCard part={{ ...PART, documents }} />)
    expect(screen.getByRole("link", { name: "Summary" })).toBeInTheDocument()
    live.unmount()
    const undone = {
      stopped_runs: [],
      kept_runs: [],
      kept_documents: [],
      deleted_documents: ["rep1"],
      kept_files: [],
      study_steps: [],
      restored_files: 0,
    }
    render(<ChangeCard part={{ ...PART, documents, undone }} />)
    expect(screen.queryByRole("link")).not.toBeInTheDocument()
    expect(screen.getByText("deleted")).toBeInTheDocument()
  })

  it("links a report the turn created that undo restored to the user's text", () => {
    const documents: ChangeCardPart["documents"] = [
      { document_id: "rep1", kind: "report", title: "Summary", action: "created" },
    ]
    const undone = {
      stopped_runs: [],
      kept_runs: [],
      kept_documents: [],
      deleted_documents: [],
      kept_files: [],
      study_steps: [],
      restored_files: 0,
    }
    render(<ChangeCard part={{ ...PART, documents, undone }} />)
    expect(screen.getByRole("link", { name: "Summary" })).toBeInTheDocument()
    expect(screen.queryByText("deleted")).not.toBeInTheDocument()
  })

  it("says kept on the report and file rows changed after the turn", () => {
    const documents: ChangeCardPart["documents"] = [
      { document_id: "rep1", kind: "report", title: "Summary", action: "created" },
    ]
    const undone = {
      stopped_runs: [],
      kept_runs: [],
      kept_documents: ["rep1"],
      deleted_documents: [],
      kept_files: ["config.yaml"],
      study_steps: [],
      restored_files: 0,
    }
    render(<ChangeCard part={{ ...PART, documents, undone }} />)
    expect(screen.getAllByText("kept")).toHaveLength(2)
    expect(screen.queryByText("deleted")).not.toBeInTheDocument()
    expect(screen.queryByText("restored")).not.toBeInTheDocument()
  })

  it("lists the kept files of a card that never diffed them, as a reaped turn's", () => {
    const documents: ChangeCardPart["documents"] = [
      { document_id: "rep1", kind: "report", title: "Summary", action: "edited" },
    ]
    const undone = {
      stopped_runs: [],
      kept_runs: [],
      kept_documents: [],
      deleted_documents: [],
      kept_files: ["config.yaml"],
      study_steps: [],
      restored_files: 0,
    }
    render(
      <ChangeCard
        part={{ ...PART, files: [], from_tree: null, to_tree: null, documents, undone }}
      />,
    )
    expect(screen.getByText("config.yaml")).toBeInTheDocument()
    expect(screen.getByText("kept")).toBeInTheDocument()
  })

  it("renders nothing for an empty part", () => {
    const { container } = render(
      <ChangeCard part={{ ...PART, files: [], from_tree: null, to_tree: null }} />,
    )
    expect(container.querySelector('[data-testid="change-card"]')).toBeNull()
    expect(screen.queryByText(/changed/)).not.toBeInTheDocument()
  })

  it("offers Undo turn only when the caller allows it", () => {
    const turn = { sessionId: "s1", messageId: "m1" }
    const without = render(<ChangeCard part={PART} turn={turn} />)
    expect(screen.queryByRole("button", { name: "Undo turn" })).not.toBeInTheDocument()
    without.unmount()
    render(<ChangeCard part={PART} turn={turn} canUndo />)
    expect(screen.getByRole("button", { name: "Undo turn" })).toBeInTheDocument()
  })

  it("offers no Undo turn on a card the turn did not settle itself, such as a forked copy", () => {
    const turn = { sessionId: "s1", messageId: "m1" }
    render(<ChangeCard part={{ ...PART, undoable: false }} turn={turn} canUndo />)
    expect(screen.queryByRole("button", { name: "Undo turn" })).not.toBeInTheDocument()
  })
})
