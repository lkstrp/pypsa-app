/**
 * `chartDirective`'s React node view, mounted through a real Tiptap editor: the inline
 * definition goes to the render route against the editor's project, the server's detail
 * shows on a refusal, and a node without a usable definition says what is missing.
 */
import userEvent from "@testing-library/user-event"
import { act, screen, waitFor } from "@testing-library/react"
import { EditorContent } from "@tiptap/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useActiveSessions } from "@/features/assistant"
import { fixture, networkDefinition } from "@/test/fixtures/charts/test-fixtures"
import type { ChartRenderResponse } from "@/lib/api/types"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { resolvedChart } from "@/test/fixtures/documents"
import { stubIntersection, stylePanes } from "@/test/intersection"
import { editorMarkdown, newReportEditor } from "./doc/editor"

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

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => vi.clearAllMocks())

const PROJECT = "44444444-4444-4444-8444-444444444444"
const NET = "results/networks/base.record"
const DIRECTIVE = `::chart{source="statistics" form="bar" networks='["${NET}"]' query='{"metric":"installed_capacity"}' title="Mine"}`

const RENDERED: ChartRenderResponse = {
  ...fixture("statistics.bar"),
  networks: [{ id: NET, name: "Base case" }],
  title: "Capacity",
}

function mount(markdown: string, getReportId?: () => string | undefined, editable = true) {
  const editor = newReportEditor({
    content: markdown,
    editable,
    projectId: PROJECT,
    getReportId,
  })
  renderApp(<EditorContent editor={editor} />, { stub: http })
  return editor
}

describe("ChartNodeView", () => {
  it("renders from the inline definition via the render POST, framed by its attrs", async () => {
    http.route("/api/v1/charts/render", RENDERED)

    mount(DIRECTIVE)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(apiRequests(http).find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      method: "POST",
      body: {
        project_id: PROJECT,
        definition: {
          source: "statistics",
          form: "bar",
          query: { metric: "installed_capacity" },
          networks: [NET],
        },
      },
    })
    // The lone node is selected, so its frame fields are inputs.
    expect(screen.getByLabelText("title")).toHaveValue("Mine")
    await waitFor(() =>
      expect(screen.getByLabelText("credit")).toHaveAttribute("placeholder", "Base case"),
    )
  })

  it("defaults the credit to the response's credit before the network names", async () => {
    http.route("/api/v1/charts/render", { ...RENDERED, credit: "Source: GADM" })

    mount(DIRECTIVE)

    await waitFor(() =>
      expect(screen.getByLabelText("credit")).toHaveAttribute("placeholder", "Source: GADM"),
    )
  })

  it("says what is missing from an incomplete definition and does not post", () => {
    mount(`::chart{source="statistics" form="bar" networks="not json"}`)

    expect(
      screen.getByText(/definition is incomplete: networks is not valid JSON/),
    ).toBeInTheDocument()
    expect(apiRequests(http).some((r) => r.path === "/api/v1/charts/render")).toBe(false)
  })

  it("shows unknown attrs in the edit popover and writes them back on save", async () => {
    http.route("/api/v1/charts/render", RENDERED)
    const editor = mount(DIRECTIVE.slice(0, -1) + ' legacy="x"}')
    await waitFor(() => expect(setOption).toHaveBeenCalled())

    await userEvent.click(await screen.findByRole("button", { name: "Edit directive" }))
    const box = screen.getByLabelText("Chart directive")
    expect((box as HTMLTextAreaElement).value).toContain('legacy="x"')

    await userEvent.clear(box)
    await userEvent.click(box)
    await userEvent.paste(DIRECTIVE.slice(0, -1) + ' extra="y"}')
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    await waitFor(() => expect(screen.queryByLabelText("Chart directive")).toBeNull())
    expect(editor.getJSON().content?.[0].attrs?.params).toEqual({ extra: "y" })
  })

  it("edits the directive in place and rejects junk", async () => {
    http.route("/api/v1/charts/render", RENDERED)
    const editor = mount(DIRECTIVE)
    await waitFor(() => expect(setOption).toHaveBeenCalled())

    await userEvent.click(await screen.findByRole("button", { name: "Edit directive" }))
    const box = screen.getByLabelText("Chart directive")
    expect(box).toHaveValue(DIRECTIVE)

    await userEvent.clear(box)
    await userEvent.type(box, "junk")
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    expect(screen.getByRole("alert")).toHaveTextContent("not a ::chart")
    expect(screen.getByLabelText("Chart directive")).toBeInTheDocument()

    const renamed = "results/networks/renamed.record"
    await userEvent.clear(box)
    await userEvent.click(box)
    await userEvent.paste(DIRECTIVE.replace(NET, renamed))
    await userEvent.click(screen.getByRole("button", { name: "Save" }))
    await waitFor(() => expect(screen.queryByLabelText("Chart directive")).toBeNull())
    expect(editor.getJSON().content?.[0].attrs?.networks).toBe(`["${renamed}"]`)
  })
})

describe("ChartNodeView citation", () => {
  const ADDRESS = "chart:4f0c2a1e-9b7d-4c3a-8e21-5a6b7c8d9e0f"
  const BY_ADDRESS = `/api/v1/projects/${PROJECT}/charts/by-address`
  const RESOLVED = resolvedChart({
    title: "Document name",
    caption: "Document caption",
    definition: networkDefinition("statistics.bar", [NET]),
  })
  const cite = (frame = "") => `::chart{address="${ADDRESS}" id="1a2b3c4d"${frame}}`

  it("draws the definition the address resolves to, under the document's title and caption", async () => {
    http.route(BY_ADDRESS, RESOLVED)
    http.route("/api/v1/charts/render", RENDERED)

    mount(cite())

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(apiRequests(http).find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      body: { project_id: PROJECT, definition: RESOLVED.definition },
    })
    expect(screen.getByLabelText("title")).toHaveAttribute("placeholder", "Document name")
    expect(screen.getByLabelText("caption")).toHaveAttribute("placeholder", "Document caption")
  })

  it("lets the directive's title and caption win", async () => {
    http.route(BY_ADDRESS, RESOLVED)
    http.route("/api/v1/charts/render", RENDERED)

    mount(cite(' title="Mine" caption="Also mine"'), undefined, false)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(screen.getByText("Mine")).toBeInTheDocument()
    expect(screen.getByText("Also mine")).toBeInTheDocument()
    expect(screen.queryByText("Document name")).not.toBeInTheDocument()
    expect(screen.queryByText("Document caption")).not.toBeInTheDocument()
  })

  it.each([
    [404, "The chart shown here was deleted."],
    [404, "Report 'q3' has no chart 'x'."],
  ])("shows a placeholder for a %i and Remove deletes the node", async (status, detail) => {
    http.route(BY_ADDRESS, { detail }, status)

    const editor = mount(`Before\n\n${cite()}`)

    expect(await screen.findByText(detail)).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Remove figure" }))
    expect(editorMarkdown(editor)).toBe("Before")
  })

  it("offers no Remove in a read-only report", async () => {
    http.route(BY_ADDRESS, { detail: "The chart shown here was deleted." }, 404)

    mount(cite(), undefined, false)

    expect(await screen.findByText("The chart shown here was deleted.")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Remove figure" })).not.toBeInTheDocument()
  })

  it("shows any other refusal as an error, not as a missing figure", async () => {
    http.route(BY_ADDRESS, { detail: "The network 'old' was deleted." }, 422)

    mount(cite())

    expect(await screen.findByRole("alert")).toHaveTextContent("The network 'old' was deleted.")
    expect(screen.queryByRole("button", { name: "Remove figure" })).not.toBeInTheDocument()
  })

  it("says the cited network is being converted instead of failing", async () => {
    http.route(BY_ADDRESS, { state: "converting", path: NET, detail: "Being prepared." }, 409)

    http.route(`/api/v1/projects/${PROJECT}/networks`, { data: [] })
    mount(cite())

    expect(await screen.findByText(`${NET} is being converted`)).toBeInTheDocument()
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })

  it("accepts an edited citing line", async () => {
    http.route(BY_ADDRESS, RESOLVED)
    http.route("/api/v1/charts/render", RENDERED)
    const editor = mount(cite())

    await userEvent.click(await screen.findByRole("button", { name: "Edit directive" }))
    const box = await screen.findByLabelText("Chart directive")
    await userEvent.clear(box)
    await userEvent.click(box)
    await userEvent.paste(`::chart{address="${ADDRESS}@2" id="1a2b3c4d"}`)
    await userEvent.click(screen.getByRole("button", { name: "Save" }))

    expect(editorMarkdown(editor)).toBe(`::chart{address="${ADDRESS}@2" id="1a2b3c4d"}`)
  })
})

describe("ChartNodeView adjust action", () => {
  function selectChart(editor: ReturnType<typeof mount>, title: string) {
    editor.state.doc.descendants((node, pos) => {
      if (node.type.name === "chartDirective" && node.attrs.title === title) {
        // jsdom has no layout, so a mousedown on the pill would make ProseMirror re-select the first node.
        editor.view.posAtCoords = () => ({ pos, inside: pos })
        act(() => {
          editor.chain().focus().setNodeSelection(pos).run()
        })
      }
    })
  }

  async function adjust(editor: ReturnType<typeof mount>, title: string, choice?: string) {
    selectChart(editor, title)
    await screen.findByRole("button", { name: "Adjust in chat" })
    await userEvent.click(screen.getByRole("button", { name: "Adjust in chat" }))
    if (choice) await userEvent.click(await screen.findByRole("button", { name: choice }))
    await userEvent.type(await screen.findByLabelText("What to change"), "group by carrier")
    const send = screen.getByRole("button", { name: "Send" })
    await waitFor(() => expect(send).toBeEnabled())
    await userEvent.click(send)
  }

  const line = (title: string, id?: string) =>
    `::chart{source="statistics" form="bar" title="${title}"${id ? ` id="${id}"` : ""}}`
  const USES_PATH = `/api/v1/projects/${PROJECT}/uses`
  const PLACE = "report:r1#charts/bbbbbbbb"
  const TWO_LINES = `${line("One", "aaaaaaaa")}\n\n${line("Two", "bbbbbbbb")}`

  beforeEach(() => {
    useActiveSessions.setState({ pendingMessage: {} })
    http.route("/api/v1/charts/render", RENDERED)
    http.route(USES_PATH, [])
  })

  it("names the report line of the chart, by its directive id", async () => {
    const editor = mount(TWO_LINES, () => "r1")
    await adjust(editor, "Two")
    expect(useActiveSessions.getState().pendingMessage[PROJECT]).toBe(
      `Adjust the chart "Two" (chart ${PLACE}): group by carrier`,
    )
  })

  it("names the line as the place for a change only here", async () => {
    http.route(USES_PATH, [
      {
        holder: "board",
        address: `network:${NET}#results/capacity`,
        title: "base",
        pinned: false,
        session_id: null,
      },
    ])
    const editor = mount(TWO_LINES, () => "r1")
    await adjust(editor, "Two", "Change only here")
    expect(useActiveSessions.getState().pendingMessage[PROJECT]).toBe(
      `Adjust the chart "Two" (chart ${PLACE}, scope ${PLACE}): group by carrier`,
    )
  })

  it("changes only the line when it pins an older version", async () => {
    const chart = "chart:4f0c2a1e-9b7d-4c3a-8e21-5a6b7c8d9e0f"
    http.route(`/api/v1/projects/${PROJECT}/charts/by-address`, (req: { url: string }) =>
      new URL(req.url).searchParams.get("address") === `${chart}@1`
        ? resolvedChart({ version: 1, newest: 1, pinned: true })
        : resolvedChart({ version: 2, newest: 2 }),
    )
    const cited = `::chart{address="${chart}@1" title="Two" id="bbbbbbbb"}`
    const editor = mount(cited, () => "r1")
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    await adjust(editor, "Two")
    expect(useActiveSessions.getState().pendingMessage[PROJECT]).toBe(
      `Adjust the chart "Two" (chart ${PLACE}, scope ${PLACE}): group by carrier`,
    )
  })

  it.each([
    ["a report", line("One", "aaaaaaaa"), undefined],
    ["a directive id", line("One"), () => "r1"],
  ])("shows no action without %s", async (_, markdown, getReportId) => {
    const editor = mount(markdown, getReportId)
    selectChart(editor, "One")
    await screen.findByRole("button", { name: "Edit directive" })
    expect(screen.queryByRole("button", { name: "Adjust in chat" })).not.toBeInTheDocument()
  })
})

describe("ChartNodeView viewport gate", () => {
  let io: ReturnType<typeof stubIntersection>
  let unstyle: () => void
  beforeEach(() => {
    io = stubIntersection()
    unstyle = stylePanes()
    http.route("/api/v1/charts/render", RENDERED)
  })
  afterEach(() => {
    unstyle()
    vi.unstubAllGlobals()
  })

  const renders = () => apiRequests(http).filter((r) => r.path === "/api/v1/charts/render")
  const second = DIRECTIVE.replace('title="Mine"', 'title="Theirs"').replace(
    "installed_capacity",
    "optimal_capacity",
  )

  function mountInPane(markdown: string) {
    const editor = newReportEditor({ content: markdown, editable: false, projectId: PROJECT })
    renderApp(
      <div data-testid="pane" className="overflow-y-auto">
        <EditorContent editor={editor} />
      </div>,
      { stub: http },
    )
    return editor
  }

  it("renders only the charts near the pane, and keeps them once they have left", async () => {
    mountInPane(`${DIRECTIVE}\n\n${second}`)

    expect(await screen.findByText("Theirs")).toBeInTheDocument()
    expect(screen.getByText("Mine")).toBeInTheDocument()
    await waitFor(() => expect(io.observers.size).toBe(2))
    expect(renders()).toHaveLength(0)
    const [first] = document.querySelectorAll("[data-type='chartDirective']")
    expect([...io.observers][0]!.options.root).toBe(screen.getByTestId("pane"))

    io.enter(first!)
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(renders()).toHaveLength(1)

    io.leave()
    expect(first!.querySelector("[data-slot='skeleton']")).toBeNull()
    expect(io.observers.size).toBe(1)
  })

  it("looks a cited chart up only once it nears the pane", async () => {
    const chart = "chart:4f0c2a1e-9b7d-4c3a-8e21-5a6b7c8d9e0f"
    const path = `/api/v1/projects/${PROJECT}/charts/by-address`
    http.route(path, resolvedChart({ definition: networkDefinition("statistics.bar", [NET]) }))
    const lookups = () => apiRequests(http).filter((r) => r.path === path)
    mountInPane(`::chart{address="${chart}@1"}\n\n::chart{address="${chart}@2"}`)
    await waitFor(() => expect(io.observers.size).toBe(2))
    expect(lookups()).toHaveLength(0)

    io.enter(document.querySelector("[data-type='chartDirective']")!)
    await waitFor(() => expect(setOption).toHaveBeenCalled())
    // The pin and its newest version.
    expect(lookups()).toHaveLength(2)
    expect(renders()).toHaveLength(1)
  })

  it("renders every chart for printing", async () => {
    mountInPane(`${DIRECTIVE}\n\n${second}`)
    await waitFor(() => expect(io.observers.size).toBe(2))

    act(() => void window.dispatchEvent(new Event("beforeprint")))

    await waitFor(() => expect(renders()).toHaveLength(2))
  })

  it("holds the charts read before until they near the pane when the report's tab comes back", async () => {
    const open = () => {
      const editor = newReportEditor({
        content: `${DIRECTIVE}\n\n${second}`,
        editable: false,
        projectId: PROJECT,
        getReportId: () => "r-kept",
      })
      return renderApp(<EditorContent editor={editor} />, { stub: http })
    }
    const { unmount } = open()
    await waitFor(() => expect(io.observers.size).toBe(2))
    io.enter(document.querySelector("[data-type='chartDirective']")!)
    unmount()
    expect(io.observers.size).toBe(0)

    open()
    await screen.findByText("Theirs")
    await waitFor(() => expect(io.observers.size).toBe(2))
    expect(
      document.querySelectorAll("[data-type='chartDirective'] [data-slot='skeleton']"),
    ).toHaveLength(2)
  })

  it("observes the pane for a chart inserted into an open report", async () => {
    const editor = mountInPane("Before")
    await screen.findByText("Before")

    const inserted = newReportEditor({ content: DIRECTIVE, editable: true, projectId: PROJECT })
    const [node] = inserted.getJSON().content!
    inserted.destroy()
    // Outside `act`, which would hold the effects back until the node is in the document.
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", false)
    editor.commands.insertContentAt(editor.state.doc.content.size, node!)

    await waitFor(() => expect(io.observers.size).toBe(1))
    expect([...io.observers][0]!.options.root).toBe(screen.getByTestId("pane"))
  })
})
