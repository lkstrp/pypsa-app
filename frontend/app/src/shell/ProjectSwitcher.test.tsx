/**
 * The project switcher: the project's name as one "Switch project" trigger
 * opening a popover with a search over all projects, recents, All projects,
 * Create project and Project settings. These tests pin the trigger, the search,
 * the recents' marking and dropped ids, navigation and new-project creation.
 */
import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { useShellStore } from "./store"
import { PROJECT, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { ProjectSwitcher } from "./ProjectSwitcher"

const PROJECTS = "/api/v1/projects/"

const projectList = (...entries: [id: string, name: string][]) => ({
  data: entries.map(([id, name]) => ({
    id,
    name,
    effective_role: "owner" as const,
    instance_visible: false,
    via_admin: false,
    path_missing: false,
    name_is_default: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  })),
  meta: { total: entries.length, offset: 0, limit: 100, count: entries.length },
})

let fetchStub: FetchStub

beforeEach(() => {
  fetchStub = stubFetch()
  useShellStore.setState({ recentProjects: [] })
  useDialogStore.setState({ open: null })
  fetchStub.route("/api/v1/projects/A", { ...PROJECT, id: "A", name: "Alpha" })
  fetchStub.route(PROJECTS, projectList(["A", "Alpha"], ["B", "Beta"], ["C", "Gamma"]))
})

function Probe() {
  const { pathname } = useLocation()
  return <div data-testid="path">{pathname}</div>
}

function renderSwitcher(initialPath = "/projects/A") {
  return renderApp(
    <>
      <ProjectSwitcher projectId={initialPath.match(/^\/projects\/([^/]+)/)?.[1] ?? ""} />
      <Probe />
    </>,
    { route: initialPath, stub: fetchStub },
  )
}

const path = () => screen.getByTestId("path").textContent
const open = async () =>
  userEvent.click(await screen.findByRole("button", { name: "Switch project" }))

describe("ProjectSwitcher", () => {
  it("renders nothing while the project lookup is pending", async () => {
    useShellStore.setState({ recentProjects: ["A", "B"] })
    renderSwitcher()

    expect(screen.queryByRole("button")).not.toBeInTheDocument()
    expect(await screen.findByRole("button", { name: "Switch project" })).toBeInTheDocument()
  })

  it("reads the project's name on the trigger, with no icon", async () => {
    renderSwitcher()

    const trigger = await screen.findByRole("button", { name: "Switch project" })
    expect(trigger).toHaveTextContent("Alpha")
    expect(trigger.querySelector("svg")).toBeNull()
  })

  it("lists recents with the URL project marked, without navigating", async () => {
    useShellStore.setState({ recentProjects: ["A", "B"] })
    renderSwitcher()

    await open()
    expect(await screen.findByRole("button", { name: "Alpha" })).toHaveAttribute(
      "aria-current",
      "true",
    )
    expect(screen.getByRole("button", { name: "Beta" })).not.toHaveAttribute("aria-current")
    expect(screen.queryByRole("button", { name: "Gamma" })).not.toBeInTheDocument()
    expect(path()).toBe("/projects/A")
  })

  it("drops ids the lookup no longer returns from the recents", async () => {
    useShellStore.setState({ recentProjects: ["Z", "A", "Y"] })
    renderSwitcher()

    await open()
    await screen.findByRole("button", { name: "Alpha" })
    const popover = screen.getByRole("dialog")
    expect(
      within(popover)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["Alpha", "All projects", "Create project", "Project settings"])
  })

  it("filters all projects by the search", async () => {
    useShellStore.setState({ recentProjects: ["A"] })
    renderSwitcher()

    await open()
    await userEvent.type(await screen.findByRole("searchbox", { name: "Search projects" }), "gam")
    expect(await screen.findByRole("button", { name: "Gamma" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Alpha" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Beta" })).not.toBeInTheDocument()
  })

  it("searches the server for projects beyond the name lookup's page", async () => {
    fetchStub.route(PROJECTS, (req) =>
      new URL(req.url).searchParams.get("filter_q")
        ? projectList(["Z", "Zeta"])
        : projectList(["A", "Alpha"]),
    )
    renderSwitcher()

    await open()
    await userEvent.type(await screen.findByRole("searchbox"), "zet")
    expect(await screen.findByRole("button", { name: "Zeta" })).toBeInTheDocument()
    const sent = fetchStub.requests.map((r) => new URL(r.url).searchParams.get("filter_q"))
    expect(sent).toContain(JSON.stringify({ type: "text", value: "zet" }))
  })

  it("says so when the search matches nothing", async () => {
    renderSwitcher()

    await open()
    await userEvent.type(await screen.findByRole("searchbox"), "zzz")
    expect(await screen.findByText("No projects match")).toBeInTheDocument()
  })

  it("navigates when a project is picked", async () => {
    useShellStore.setState({ recentProjects: ["A", "B"] })
    renderSwitcher()

    await open()
    await userEvent.click(await screen.findByRole("button", { name: "Beta" }))
    expect(path()).toBe("/projects/B")
  })

  it("navigates to all projects", async () => {
    renderSwitcher()

    await open()
    await userEvent.click(await screen.findByRole("button", { name: "All projects" }))
    expect(path()).toBe("/projects")
  })

  it("opens the edit dialog from Project settings on its own default tab", async () => {
    renderSwitcher()

    await open()
    await userEvent.click(await screen.findByRole("button", { name: "Project settings" }))

    // No tab forced: EditProjectTabs picks General for an owner, Members otherwise.
    expect(useDialogStore.getState().open).toEqual({ kind: "edit-project", projectId: "A" })
  })
})

describe("ProjectSwitcher create project", () => {
  const NEW_ID = "44444444-4444-4444-4444-444444444444"

  it("creates a nameless project, navigates to it and opens no dialog", async () => {
    renderSwitcher()

    await open()
    fetchStub.reply({
      id: NEW_ID,
      name: "Untitled project 1",
      effective_role: "owner",
      instance_visible: false,
      via_admin: false,
      path_missing: false,
      name_is_default: true,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    })
    await userEvent.click(await screen.findByRole("button", { name: "Create project" }))

    await screen.findByText(`/projects/${NEW_ID}`)
    const post = fetchStub.requests.find((r) => r.method === "POST" && r.path === PROJECTS)
    expect(post?.body).toEqual({})
    expect(useDialogStore.getState().open).toBeNull()
  })
})
