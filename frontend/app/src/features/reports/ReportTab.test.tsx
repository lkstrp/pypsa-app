/**
 * The report tab end to end, markdown in as blocks, an edit debounced out as
 * markdown with the concurrency token, a 409 adopting the server's copy and
 * stashing the local draft, a viewer with no editing surface, a title edit
 * on the same autosave beat, the empty-report ghost line, and delete closing
 * the tab. ProseMirror measures the DOM, which jsdom does not do, so edits
 * are driven through the editor's own transaction API (exposed as
 * `__reportEditor` in test mode) rather than simulated typing, the same
 * jsdom gap the CodeMirror editor this replaces needed stubbed.
 */
import { PaneState } from "@/workspace/stage/PaneState"
import { fireEvent, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Activity, useState } from "react"
import type { Editor } from "@tiptap/core"
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { clearStash, peekStash, stashDraft } from "./drafts"
import { QueryBoundary } from "@/components/QueryBoundary"
import { TabProvider, refOf, useLayoutStore, useOpenDescriptors } from "@/workspace"
import { seedTabs, stageKeys } from "@/workspace/layout/test-support"
import type { ReportDocument } from "@/lib/api/types"
import { reportDoc } from "@/test/fixtures/documents"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { DeleteReportConfirm } from "./confirms"
import ReportTab from "./ReportTab"

Range.prototype.getClientRects = () =>
  ({
    length: 0,
    item: () => null,
    [Symbol.iterator]: [][Symbol.iterator],
  }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let http: FetchStub

const PROJECT_ID = "p1"
const REPORT_ID = "r1"

const report = (
  partial: Partial<Omit<ReportDocument, "body" | "version">> & {
    markdown?: string
    version?: number
  } = {},
): ReportDocument =>
  reportDoc({
    id: REPORT_ID,
    name: "Overview",
    slug: "overview",
    markdown: "## Section\n\nSome text.",
    project_id: PROJECT_ID,
    ...partial,
  })

const project = {
  id: PROJECT_ID,
  name: "Alpha",
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-08-01T00:00:00Z",
  updated_at: "2026-08-01T00:00:00Z",
}

/** Reads the live open surface so a store-driven state patch re-renders the tab. */
function Harness() {
  const desc = useOpenDescriptors()[0]
  const open = useDialogStore((s) => s.open)
  const close = useDialogStore((s) => s.close)
  if (!desc) return null
  const placeholder = (
    <PaneState
      kind="missing"
      noun="report"
      onClose={() => useLayoutStore.getState().close(refOf(desc))}
    />
  )
  return (
    <TabProvider groupId="g1" desc={desc}>
      <QueryBoundary notFound={placeholder}>
        <QueryBoundary notFound={placeholder}>
          <ReportTab />
        </QueryBoundary>
      </QueryBoundary>
      {open?.kind === "delete-report" && (
        <DeleteReportConfirm request={open} onOpenChange={(o) => !o && close()} />
      )}
    </TabProvider>
  )
}

const seedTab = () => {
  seedTabs([{ kind: "report", reportId: REPORT_ID, projectId: PROJECT_ID }])
}

const setup = () => {
  seedTab()
  renderApp(<Harness />, { stub: http })
}

const liveEditor = () => (globalThis as Record<string, unknown>).__reportEditor as Editor

// The kind lazy-loads its sections; a cold chunk makes the first render slower than findBy's timeout.
beforeAll(() => import("./sections"), 30_000)

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/projects/p1", project)
  // The `@` picker's lists load beside the report; empty ones keep them out of the way.
  http.route("/api/v1/runs/", {
    data: [],
    meta: { total: 0, count: 0, offset: 0, limit: 500 },
  })
  http.route("/api/v1/projects/p1/networks", { data: [] })
  http.route("/api/v1/projects/p1/documents", [])
  clearStash(REPORT_ID)
  useDialogStore.setState({ open: null })
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
})

describe("ReportTab", () => {
  it("renders the markdown as blocks in a named body editor, without a section bar", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    setup()

    expect(await screen.findByRole("heading", { name: "Section", level: 2 })).toBeInTheDocument()
    expect(screen.getByText("Some text.")).toBeInTheDocument()
    expect(screen.getByRole("textbox", { name: "Report body" })).toBeInTheDocument()
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument()
  })

  // The phone hides the stage behind the chat this way, which runs every effect cleanup.
  const hideable = async () => {
    function Hideable() {
      const [hidden, setHidden] = useState(false)
      return (
        <>
          <button type="button" onClick={() => setHidden((v) => !v)}>
            flip
          </button>
          <Activity mode={hidden ? "hidden" : "visible"}>
            <Harness />
          </Activity>
        </>
      )
    }
    seedTab()
    renderApp(<Hideable />, { stub: http })
    await screen.findByText("Some text.")
    const user = userEvent.setup()
    return () => user.click(screen.getByRole("button", { name: "flip" }))
  }

  it("keeps the report and its edit through a hidden Activity", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const flip = await hideable()
    liveEditor().chain().focus("end").insertContent(" Kept.").run()
    http.reply(report({ markdown: "## Section\n\nSome text. Kept.", version: 2 }))

    await flip()
    await flip()

    expect(await screen.findByText("Some text. Kept.")).toBeVisible()
    expect(liveEditor().isDestroyed).toBe(false)
  })

  it("comes back with the server copy when the save on hiding conflicts", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const flip = await hideable()
    liveEditor().chain().focus("end").insertContent(" Mine.").run()
    const server = report({ markdown: "## Section\n\nTheir text.", version: 6 })
    http.reply({ detail: "This report changed since you opened it.", document: server }, 409)

    await flip()
    await vi.waitFor(() => expect(peekStash(REPORT_ID)?.markdown).toContain("Mine."))
    await flip()

    expect(await screen.findByText("Their text.")).toBeVisible()
    expect(screen.queryByText("Some text. Mine.")).not.toBeInTheDocument()
  })

  const putBodies = () =>
    apiRequests(http)
      .filter((r) => r.method === "PUT")
      .map((r) => r.body as { version: number; name?: string; body?: { markdown: string } })
  const nextPut = async (n: number) => {
    await vi.waitFor(() => expect(putBodies()).toHaveLength(n), { timeout: 3000 })
    return putBodies()[n - 1]
  }
  const retitle = () =>
    fireEvent.change(screen.getByRole("textbox", { name: "Report title" }), {
      target: { value: "Renamed" },
    })

  const conflictWhileHidden = async (markdown: string) => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const flip = await hideable()
    liveEditor().chain().focus("end").insertContent(" Mine.").run()
    const server = report({ markdown, version: 6 })
    http.reply({ detail: "This report changed since you opened it.", document: server }, 409)
    await flip()
    await vi.waitFor(() => expect(peekStash(REPORT_ID)?.markdown).toContain("Mine."))
    await flip()
    await screen.findByText(/text\./)
  }

  it("saves an edit back to the old text after a conflict while hidden", async () => {
    await conflictWhileHidden("## Section\n\nTheir text.")
    http.reply(report({ version: 7 }))
    liveEditor().commands.setContent("## Section\n\nSome text.", {
      contentType: "markdown",
      emitUpdate: true,
    })

    expect(await nextPut(2)).toMatchObject({
      version: 6,
      body: { markdown: "## Section\n\nSome text." },
    })
  })

  it("sends no body with a rename after a conflict while hidden", async () => {
    // Not the editor's own spelling of bold, so the stored text is no baseline.
    await conflictWhileHidden("## Section\n\n__Their__ text.")
    http.reply(report({ name: "Renamed", version: 6 }))
    retitle()

    const put = await nextPut(2)
    expect(put.name).toBe("Renamed")
    expect(put).not.toHaveProperty("body")
  })

  it("sends no body with a rename after the save on hiding rewrote the text", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const flip = await hideable()
    liveEditor().chain().focus("end").insertContent(" Kept.").run()
    const stored = report({ markdown: "## Section\n\n__Some__ text. Kept.", version: 2 })
    http.reply(stored)
    await flip()
    await nextPut(1)
    await flip()
    await screen.findByText(/text\. Kept\./)
    http.reply({ ...stored, name: "Renamed" })
    retitle()

    const put = await nextPut(2)
    expect(put.name).toBe("Renamed")
    expect(put).not.toHaveProperty("body")
  })

  it("gives a viewer no editing surface", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report({ effective_role: "viewer" }))
    setup()

    await screen.findByText("Some text.")
    expect(liveEditor().isEditable).toBe(false)
    expect(screen.getByRole("textbox", { name: "Report title" })).toHaveAttribute("readonly")
  })

  it("moves focus into the body on Enter in the title, not on one that commits an IME composition", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/projects/p1/documents/r1", report())
    setup()

    const title = await screen.findByRole("textbox", { name: "Report title" })
    await vi.waitFor(() => expect(liveEditor()).toBeTruthy())
    title.focus()
    fireEvent.keyDown(title, { key: "Enter", isComposing: true })
    await vi.advanceTimersByTimeAsync(1000)
    expect(liveEditor().isFocused).toBe(false)
    expect(document.activeElement).toBe(title)

    fireEvent.keyDown(title, { key: "Enter" })
    await vi.advanceTimersByTimeAsync(1000)
    expect(liveEditor().isFocused).toBe(true)
    vi.useRealTimers()
  })

  it("clears the title input without ever saving a blank name", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    http.route("/api/v1/projects/p1/documents/r1", report())
    setup()

    const title = await screen.findByRole("textbox", { name: "Report title" })
    fireEvent.change(title, { target: { value: "  " } })
    expect(title).toHaveValue("  ")

    await vi.advanceTimersByTimeAsync(900)
    expect(apiRequests(http).some((r) => r.method === "PUT")).toBe(false)

    // Typing a real name afterwards still commits normally.
    fireEvent.change(title, { target: { value: "New name" } })
    http.reply(report({ name: "New name", version: 2 }))
    await vi.advanceTimersByTimeAsync(900)

    const put = apiRequests(http).find((r) => r.method === "PUT")
    expect(put?.body).toMatchObject({ name: "New name" })
    vi.useRealTimers()
  })

  it("shows the placeholder title and the ghost line for an empty report", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report({ name: "", markdown: "" }))
    setup()

    const title = await screen.findByRole("textbox", { name: "Report title" })
    expect(title).toHaveAttribute("placeholder", "Untitled report")
    await waitFor(() => expect(document.querySelector(".is-editor-empty")).toBeInTheDocument())
  })

  it("shows the placeholder and clears the stash once the delete is confirmed", async () => {
    stashDraft(REPORT_ID, { markdown: "Mine, unsaved." })
    http.route("/api/v1/projects/p1/documents/r1", report())
    setup()

    await screen.findByText("Some text.")
    await userEvent.click(screen.getByRole("button", { name: "More actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete report" }))
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument()

    http.reply({ message: "Report deleted" })
    // The refetch the delete triggers meets the 404 that turns the tab into a placeholder.
    http.route("/api/v1/projects/p1/documents/r1", { detail: "Report not found" }, 404)
    await userEvent.click(screen.getByRole("button", { name: "Delete report" }))

    expect(await screen.findByText(/no longer exists/)).toBeInTheDocument()
    await waitFor(() => expect(peekStash(REPORT_ID)).toBeUndefined())
  })

  it("keeps the delete confirm open with the error when the delete fails", async () => {
    stashDraft(REPORT_ID, { markdown: "Mine, unsaved." })
    http.route("/api/v1/projects/p1/documents/r1", report())
    setup()

    await screen.findByText("Some text.")
    await userEvent.click(screen.getByRole("button", { name: "More actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Delete report" }))
    await screen.findByRole("alertdialog")

    http.reply({ detail: "Database unavailable" }, 500)
    await userEvent.click(screen.getByRole("button", { name: "Delete report" }))

    expect(await screen.findByRole("alert")).toHaveTextContent("Database unavailable")
    expect(screen.getByRole("alertdialog")).toBeInTheDocument()
    expect(stageKeys()).toHaveLength(1)
    expect(peekStash(REPORT_ID)).toBeDefined()
  })

  it("shows a stashed draft as a banner over the fetched copy and discards it", async () => {
    stashDraft(REPORT_ID, { markdown: "Mine, unsaved." })
    http.route("/api/v1/projects/p1/documents/r1", report())
    setup()

    await screen.findByText("Some text.")
    expect(screen.getByText("Edits from an earlier session were not saved.")).toBeInTheDocument()
    expect(screen.queryByText("Mine, unsaved.")).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Discard" }))
    expect(
      screen.queryByText("Edits from an earlier session were not saved."),
    ).not.toBeInTheDocument()
    expect(peekStash(REPORT_ID)).toBeUndefined()
  })
})
