/** The admin projects list is read-only: it shows who owns what and how much is in it, and a row leads to the project. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { ProjectsTab } from "./ProjectsTab"

const PROJECT_ID = "33333333-3333-3333-3333-333333333333"

const project = {
  id: PROJECT_ID,
  name: "Nordics 2040",
  instance_visible: false,
  owners: [{ id: "u1", username: "maggie" }],
  member_count: 3,
  run_count: 5,
  report_count: 1,
  session_count: 4,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

const setup = (projects: (typeof project)[] = [project]) => {
  http.route("/api/v1/admin/projects", {
    data: projects,
    meta: { count: projects.length, limit: 25, offset: 0, total: projects.length },
  })
  renderApp(
    <>
      <Routes>
        <Route path="/admin/projects" element={<ProjectsTab />} />
        <Route path="/projects/:projectId" element={<div>project detail</div>} />
      </Routes>
      <LocationProbe />
    </>,
    { route: "/admin/projects", stub: http },
  )
}

const location = () => screen.getByTestId("location").textContent

describe("ProjectsTab", () => {
  it("lists a project's name, owners, member count and content counts", async () => {
    setup()
    expect(await screen.findByText("Nordics 2040")).toBeInTheDocument()
    expect(screen.getByText("maggie")).toBeInTheDocument()
    expect(screen.getByText("3")).toBeInTheDocument()
    expect(screen.getByText("5 runs · 1 report · 4 chats")).toBeInTheDocument()
    expect(screen.queryByLabelText("Visible to everyone on this instance")).not.toBeInTheDocument()
  })

  it("joins the owners, marks an instance-visible project, drops zero counts and singularises one", async () => {
    setup([
      {
        ...project,
        instance_visible: true,
        owners: [
          { id: "u1", username: "maggie" },
          { id: "u2", username: "bob" },
        ],
        run_count: 1,
        report_count: 0,
        session_count: 2,
      },
    ])
    expect(await screen.findByText("maggie, bob")).toBeInTheDocument()
    expect(screen.getByLabelText("Visible to everyone on this instance")).toBeInTheDocument()
    expect(screen.getByText("1 run · 2 chats")).toBeInTheDocument()
  })

  it("navigates to the project on a row click", async () => {
    setup()
    await userEvent.click(await screen.findByText("Nordics 2040"))
    await waitFor(() => expect(location()).toBe(`/projects/${PROJECT_ID}`))
  })

  it("shows an empty state with no projects", async () => {
    setup([])
    expect(await screen.findByText(/no projects/i)).toBeInTheDocument()
  })

  it("sends q as filter_q and offers to clear it when nothing matches", async () => {
    http.route("/api/v1/admin/projects", {
      data: [],
      meta: { count: 0, limit: 25, offset: 0, total: 0 },
    })
    renderApp(<ProjectsTab />, { stub: http, route: "/?q=zzz" })
    expect(await screen.findByText("No projects match this filter.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeInTheDocument()
    expect(screen.getByPlaceholderText("Search projects…")).toHaveValue("zzz")
    const list = http.requests.find((r) => r.path === "/api/v1/admin/projects")!
    expect(new URL(list.url).searchParams.get("filter_q")).toContain("zzz")
  })
})
