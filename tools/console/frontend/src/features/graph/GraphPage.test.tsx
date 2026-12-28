/** The Graph page over the query harness. */
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { AppRoutes } from "@/App"
import { GraphMap } from "@/components/graph/GraphMap"
import { edgeKey } from "@/components/graph/layout"
import type { components } from "@/lib/api/schema"
import { GRAPH_DEFINITION, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"

type Version = components["schemas"]["GraphVersion"]

const NEWEST_HASH = "0bd5a122c827889c1fd0f3dc6fb064241523d2f3d05ad5723d46ab3507f493f0"
const OLDER_HASH = "0ld0ld0ld0ld"
const NEWEST: Version = {
  hash: NEWEST_HASH,
  first_seen: "2026-02-01T09:00:00Z",
  last_seen: "2026-02-03T10:00:00Z",
  nodes: 8,
  edges: 21,
}
const OLDER: Version = {
  hash: OLDER_HASH,
  first_seen: "2026-01-01T09:00:00Z",
  last_seen: "2026-01-02T10:00:00Z",
  nodes: 1,
  edges: 0,
}
const OLDER_DEFINITION: components["schemas"]["GraphDefinition"] = {
  hash: OLDER.hash,
  nodes: [{ ...GRAPH_DEFINITION.nodes.find((n) => n.id === "chat")!, description: "The old chat." }],
  edges: [],
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/graph/definitions", [NEWEST, OLDER])
  http.route(`/api/graph/definitions/${NEWEST_HASH}`, GRAPH_DEFINITION)
  http.route(`/api/graph/definitions/${OLDER_HASH}`, OLDER_DEFINITION)
})

function Where() {
  return <output data-testid="where">{useLocation().search}</output>
}

function mount(path = "/graph") {
  const Wrapper = wrapper(testQueryClient(), [path])
  return render(
    <Wrapper>
      <AppRoutes />
      <Where />
    </Wrapper>,
  )
}

const panel = () => within(screen.getByRole("complementary", { name: "Node" }))
const node = (id: string) => screen.getByRole("button", { name: new RegExp(`^${id},`) })

describe("GraphPage", () => {
  it("opens the newest version with the entry node selected", async () => {
    mount()
    expect(await screen.findByRole("button", { name: /^chat,/ })).toHaveAttribute("aria-pressed", "true")
    expect(panel().getByRole("heading", { name: "chat" })).toBeInTheDocument()
    expect(screen.getByText("8 nodes")).toBeInTheDocument()
    expect(screen.getByText("21 edges")).toBeInTheDocument()
    expect(screen.getByRole("combobox", { name: "Version" })).toHaveTextContent(
      "0bd5a12 · 2026-02-03 10:00:00 · newest",
    )
    expect(screen.getByRole("navigation", { name: "Main" })).toHaveTextContent("SessionsGraphInbox")
  })

  it("shows a node's detail on click and on Enter and Space, and puts it in the link", async () => {
    mount()
    await screen.findByRole("button", { name: /^chat,/ })

    await userEvent.click(node("study_scope"))
    expect(panel().getByRole("heading", { name: "study_scope" })).toBeInTheDocument()
    expect(screen.getByTestId("where")).toHaveTextContent("?node=study_scope")
    expect(panel().getByText("standard")).toBeInTheDocument()
    expect(panel().getByText("model when fetched")).toBeInTheDocument()
    expect(panel().getByText("gpt-test")).toBeInTheDocument()
    expect(panel().getByText("StudyStart: watches, topic, settled")).toBeInTheDocument()
    expect(panel().getByText("specs_ready")).toBeInTheDocument()
    expect(panel().getByText("next to study_bundle, if bundle_ready")).toBeInTheDocument()
    expect(panel().getByText("spawn to watch, non-blocking")).toBeInTheDocument()
    expect(panel().getByText("next from chat")).toBeInTheDocument()
    expect(panel().getByRole("heading", { name: "Scope" })).toBeInTheDocument()

    node("diagnosis").focus()
    await userEvent.keyboard("{Enter}")
    expect(panel().getByRole("heading", { name: "diagnosis" })).toBeInTheDocument()
    expect(panel().getByText(/^DiagnosisReport: outcome, run_id/)).toBeInTheDocument()

    node("watch").focus()
    await userEvent.keyboard(" ")
    expect(panel().getByRole("heading", { name: "watch" })).toBeInTheDocument()
    expect(panel().getByText("A job node has no prose.")).toBeInTheDocument()
  })

  it("opens each node's detail at its top", async () => {
    mount()
    await screen.findByRole("button", { name: /^chat,/ })
    screen.getByRole("complementary", { name: "Node" }).scrollTop = 200

    await userEvent.click(node("study_scope"))

    expect(screen.getByRole("complementary", { name: "Node" }).scrollTop).toBe(0)
  })

  it("names next, spawn and conditions apart", async () => {
    mount()
    await screen.findByRole("button", { name: /^chat,/ })
    expect(screen.getByRole("img", { name: "next from chat to study_scope" })).toBeInTheDocument()
    expect(screen.getByRole("img", { name: "spawn from chat to watch, non-blocking" })).toBeInTheDocument()
    expect(screen.getByRole("img", { name: "spawn from chat to diagnosis, blocking" })).toBeInTheDocument()
    expect(
      screen.getByRole("img", { name: "next from study_bundle to study_results, if run_settled" }),
    ).toBeInTheDocument()
  })

  it("loads an older version from the picker and from the link", async () => {
    mount("/graph?node=study_scope")
    await screen.findByRole("button", { name: /^chat,/ })
    await userEvent.click(screen.getByRole("combobox", { name: "Version" }))
    await userEvent.click(await screen.findByRole("option", { name: "0ld0ld0 · 2026-01-02 10:00:00" }))

    expect(await screen.findByText("The old chat.")).toBeInTheDocument()
    expect(screen.getByTestId("where")).toHaveTextContent(`version=${OLDER.hash}`)
    expect(screen.getByText("1 node")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^study_scope,/ })).not.toBeInTheDocument()
  })

  it.each(["a%2Fb", ""])("renders NotFound for the malformed version '%s'", async (version) => {
    mount(`/graph?version=${version}`)
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument()
  })

  it("says why there is nothing to draw", async () => {
    http.route("/api/graph/definitions", [])
    mount()
    expect(await screen.findByText(/first span with a graph hash/)).toHaveTextContent(/must be an admin/)
  })

  it.each([
    ["the version list", "/api/graph/definitions", "/graph"],
    ["a version", "/api/graph/definitions/gone", "/graph?version=gone"],
  ])("shows an error when %s does not load", async (_, api, path) => {
    http.route(api, { detail: "boom" }, 404)
    mount(path)
    expect(await screen.findByText("boom")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /retry/i })).toBeInTheDocument()
  })
})

describe("GraphMap overlay", () => {
  it("names the taken edges, the visited nodes and the current one", () => {
    const Wrapper = wrapper(testQueryClient())
    render(
      <Wrapper>
        <GraphMap
          definition={GRAPH_DEFINITION}
          selectedNode="study_scope"
          onSelectNode={() => {}}
          overlay={{
            takenEdges: new Set([edgeKey("chat", "study_scope", "next")]),
            visitedNodes: new Set(["chat", "study_scope"]),
            currentNode: "study_scope",
            hotEdge: edgeKey("chat", "study_scope", "next"),
          }}
        />
      </Wrapper>,
    )
    expect(screen.getByRole("img", { name: "next from chat to study_scope, taken, selected" })).toBeInTheDocument()
    expect(screen.getByRole("img", { name: "next from study_scope to chat, not taken" })).toBeInTheDocument()
    expect(node("study_scope")).toHaveAccessibleName("study_scope, interactive, current")
    expect(node("chat")).toHaveAccessibleName("chat, interactive, entry, visited")
    expect(node("watch")).toHaveAccessibleName("watch, job, not visited")
  })
})
