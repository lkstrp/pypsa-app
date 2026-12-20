/** StartRecents: the start screen's recent projects under the composer. */
import { screen } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useLayoutStore } from "@/workspace"
import { StartRecents } from "./StartRecents"
import { useShellStore } from "./store"

let http: FetchStub

const summary = (id: string, name: string) => ({
  id,
  name,
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

const route = (ids: string[]) =>
  http.route("/api/v1/projects/", {
    data: ids.map((id) => summary(id, `Project ${id}`)),
    meta: { count: ids.length, limit: 100, offset: 0, total: ids.length },
  })

beforeEach(() => {
  http = stubFetch()
  useShellStore.setState({ recentProjects: [] })
  useLayoutStore.setState({ activeProjectId: null })
})

describe("StartRecents", () => {
  it("lists up to three recents as links and links All projects to /projects", async () => {
    route(["P1", "P2", "P3", "P4"])
    useShellStore.setState({ recentProjects: ["P1", "P2", "P3", "P4"] })
    renderApp(<StartRecents />, { stub: http })

    const first = await screen.findByRole("link", { name: /Project P1/ })
    expect(first).toHaveAttribute("href", "/projects/P1")
    expect(screen.getByRole("link", { name: /Project P3/ })).toBeTruthy()
    expect(screen.queryByRole("link", { name: /Project P4/ })).toBeNull()
    expect(screen.getByText("Recent projects")).toBeTruthy()
    expect(screen.getByRole("link", { name: "All projects" })).toHaveAttribute("href", "/projects")
  })

  it("renders nothing without recents", async () => {
    route(["P1"])
    const { container } = renderApp(<StartRecents />, { stub: http })
    await new Promise((r) => setTimeout(r, 20))
    expect(container).toBeEmptyDOMElement()
  })
})
