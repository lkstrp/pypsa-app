/** `tableDirective`'s React node view, mounted through a real Tiptap editor. */
import userEvent from "@testing-library/user-event"
import { act, screen, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { beforeEach, describe, expect, it } from "vitest"
import type { TableRenderResponse } from "@/lib/api/types"
import { tableDoc } from "@/test/fixtures/documents"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { editorMarkdown, newReportEditor } from "./doc/editor"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const BY_ID = "/api/v1/projects/p1/documents/t1"
const LINE = '::table{address="table:t1@2"}'

const RENDERED: TableRenderResponse = {
  title: "Costs",
  columns: [
    { name: "carrier", numeric: false },
    { name: "cost", numeric: true },
  ],
  rows: [["wind", 1]],
  total_rows: 1,
  unit: "EUR",
  networks: [],
  notes: [],
}

function mount(markdown: string, editable = true) {
  const editor = newReportEditor({ content: markdown, editable, projectId: "p1" })
  renderApp(<EditorContent editor={editor} />, { stub: http })
  return editor
}

function routeTable(caption: string | null = "Document caption") {
  http.route(BY_ID, tableDoc({ version: 2, caption }))
  http.route("/api/v1/tables/render", RENDERED)
}

describe("TableNodeView", () => {
  it("draws the cited version under its name, with the document's caption", async () => {
    routeTable()

    mount(LINE)

    expect(await screen.findByRole("cell", { name: "wind" })).toBeInTheDocument()
    const read = http.requests.find((r) => r.path === BY_ID)!
    expect(new URL(read.url).searchParams.get("version")).toBe("2")
    expect(apiRequests(http).find((r) => r.path === "/api/v1/tables/render")).toMatchObject({
      body: { project_id: "p1", definition: { files: ["data/costs.csv"] } },
    })
    expect(screen.getByText("Indicators")).toBeInTheDocument()
    expect(screen.getByText("Document caption")).toBeInTheDocument()
  })

  it("lets the directive's caption win", async () => {
    routeTable()

    mount('::table{address="table:t1@2" caption="Mine"}')

    expect(await screen.findByText("Mine")).toBeInTheDocument()
    expect(screen.queryByText("Document caption")).not.toBeInTheDocument()
  })

  it("is deleted as a whole once selected", async () => {
    routeTable()
    const editor = mount(`Before\n\n${LINE}`)
    await screen.findByRole("cell", { name: "wind" })

    let at = -1
    editor.state.doc.forEach((node, pos) => {
      if (node.type.name === "tableDirective") at = pos
    })
    act(() => {
      editor.chain().setNodeSelection(at).deleteSelection().run()
    })

    expect(editorMarkdown(editor)).toBe("Before")
  })

  it("offers removal of a deleted table", async () => {
    http.route(BY_ID, { detail: "The table was deleted." }, 404)
    const editor = mount(`Before\n\n${LINE}`)

    expect(await screen.findByText("The table was deleted.")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Remove table" }))

    await waitFor(() => expect(editorMarkdown(editor)).toBe("Before"))
  })

  it("offers no removal in a read-only report", async () => {
    http.route(BY_ID, { detail: "The table was deleted." }, 404)

    mount(LINE, false)

    expect(await screen.findByText("The table was deleted.")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Remove table" })).not.toBeInTheDocument()
  })

  it("shows any other refusal as an error", async () => {
    http.route(BY_ID, { detail: "Not allowed here." }, 422)

    mount(LINE)

    expect(await screen.findByRole("alert")).toHaveTextContent("Not allowed here.")
  })

  it("keeps the drawn table when a background refetch fails", async () => {
    routeTable()
    const editor = newReportEditor({ content: LINE, editable: true, projectId: "p1" })
    const { client } = renderApp(<EditorContent editor={editor} />, { stub: http })
    await screen.findByRole("cell", { name: "wind" })

    http.route(BY_ID, { detail: "Unavailable." }, 500)
    // Observers are notified a tick after the refetch settles.
    await act(async () => {
      await client.refetchQueries()
      await new Promise((resolve) => setTimeout(resolve))
    })

    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(screen.getByRole("cell", { name: "wind" })).toBeInTheDocument()
  })
})
