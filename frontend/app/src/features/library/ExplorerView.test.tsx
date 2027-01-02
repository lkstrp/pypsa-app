/** The Explorer view at the app shell, beside the rail or in the drawer. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { AppShell } from "@/shell/AppShell"
import { useShellStore } from "@/shell/store"
import { resetLayoutStore, stageKeys } from "@/workspace/layout/test-support"
import { openInNewGroup, openTab, useLayoutStore } from "@/workspace"
import {
  LIST_META,
  NETWORK_ENTRY,
  PROJECT,
  RUN,
  RUN_JOBS,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { useFolds } from "./folds"

const network = (path: string, name: string) => ({
  ...NETWORK_ENTRY,
  path,
  name,
  origin: "upload" as const,
})

const run = (id: string, status: (typeof RUN)["status"]) => ({
  ...RUN,
  id,
  project_id: "p1",
  configfile: `config/${id}.yaml`,
  status,
})

const width = window.innerWidth
let stub: FetchStub

beforeEach(() => {
  stub = stubFetch()
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("p1")
  useShellStore.setState(useShellStore.getInitialState())
  useFolds.setState(useFolds.getInitialState())
  useDialogStore.setState({ open: null })
  stub.route("/api/v1/projects/", { data: [PROJECT], meta: { ...LIST_META, count: 1, total: 1 } })
  routeProject(stub, PROJECT, {
    networks: [network("n1", "Base case"), network("n2", "Winter peak")],
  })
  stub.route("/api/v1/agent/sessions/", [])
  stub.route("/api/v1/runs/", {
    data: [run("r1", RUN.status)],
    meta: { ...LIST_META, total: 1, count: 1 },
  })
})

afterEach(() => {
  window.innerWidth = width
})

const render = ({ runs = true }: { runs?: boolean } = {}) =>
  renderApp(
    <Routes>
      <Route element={<AppShell />}>
        <Route path="/projects/:projectId/*" element={null} />
      </Route>
    </Routes>,
    { route: "/projects/p1", stub, auth: { version: { runs_enabled: runs } } },
  )

const panel = () => screen.getByRole("region", { name: "Explorer" })
const inPanel = () => within(panel())
// The loading stand-in is a region of the same name, so look the panel up again on each retry.
const button = (name: RegExp | string) => waitFor(() => inPanel().getByRole("button", { name }))
const rail = (name: string) =>
  within(screen.getByRole("navigation", { name: "Rail" })).getByRole("button", { name })
// The role lands with the project, and gives rows their menus by remounting them.
const settled = async () => {
  await button("Add")
  await button(/base case/i)
}
const open = async (opts?: { runs?: boolean }) => {
  render(opts)
  await userEvent.click(rail("Explorer"))
  await settled()
}

describe("ExplorerView", () => {
  it("opens a tab on a row click and stays open", async () => {
    await open()
    await userEvent.click(await button(/base case/i))
    expect(stageKeys()).toEqual(["network:n1"])
    expect(panel()).toBeInTheDocument()
  })

  it("marks the group's active row and the other open rows", async () => {
    await open()
    await userEvent.click(await button(/base case/i))
    await userEvent.click(await button(/winter peak/i))
    const base = await button(/base case/i)
    const winter = await button(/winter peak/i)
    expect(winter).toHaveAttribute("aria-current", "true")
    expect(winter).not.toHaveAttribute("aria-description")
    expect(base).not.toHaveAttribute("aria-current")
    expect(base).toHaveAttribute("aria-description", "Open in a tab")

    await userEvent.click(base)
    expect(stageKeys()).toEqual(["network:n1", "network:n2"])
    expect(base).toHaveAttribute("aria-current", "true")
    expect(winter).toHaveAttribute("aria-description", "Open in a tab")
  })

  it("marks the active row of each group", async () => {
    await open()
    act(() => {
      openTab({ kind: "network", path: "n1", projectId: "p1" })
      openInNewGroup({ kind: "network", path: "n2", projectId: "p1" })
    })
    expect(await button(/base case/i)).toHaveAttribute("aria-current", "true")
    expect(await button(/winter peak/i)).toHaveAttribute("aria-current", "true")
  })

  it("keeps a folded section folded across views, and a search opens it", async () => {
    await open()
    const header = await button(/^Networks.*2$/)
    expect(header).toHaveAttribute("aria-expanded", "true")
    expect(header).toHaveTextContent("2")
    await userEvent.click(header)
    expect(inPanel().queryByRole("button", { name: /base case/i })).toBeNull()

    await userEvent.click(rail("Chats"))
    await screen.findByRole("region", { name: "Chats" })
    await userEvent.click(rail("Explorer"))
    expect(await button(/^Networks.*2$/)).toHaveAttribute("aria-expanded", "false")

    await userEvent.click(await button("Filter"))
    await userEvent.keyboard("winter")
    expect(await button(/winter peak/i)).toBeInTheDocument()
    expect(await button(/^Networks.*1$/)).toHaveAttribute("aria-expanded", "true")
  })

  it("shows the search and chips behind Filter, and clears both on hiding", async () => {
    await open()
    expect(inPanel().queryByRole("textbox")).toBeNull()
    await userEvent.click(await button("Filter"))
    expect(inPanel().getByRole("textbox", { name: "Search library" })).toHaveFocus()
    await userEvent.keyboard("winter")
    await userEvent.click(inPanel().getByRole("button", { name: "Networks", pressed: false }))
    expect(inPanel().queryByRole("button", { name: /r1/ })).toBeNull()
    expect(inPanel().queryByRole("button", { name: /base case/i })).toBeNull()

    await userEvent.click(await button("Filter"))
    expect(inPanel().queryByRole("textbox")).toBeNull()
    expect(await button(/base case/i)).toBeInTheDocument()
    expect(await button(/r1/)).toBeInTheDocument()
    await userEvent.click(await button("Filter"))
    expect(inPanel().getByRole("textbox", { name: "Search library" })).toHaveValue("")
    expect(inPanel().getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true")
  })

  it("offers every kind's new actions in one Add menu", async () => {
    await open()
    await userEvent.click(await button("Add"))
    const items = await screen.findAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual([
      "Create report",
      "Import network",
      "Create map",
    ])
    expect(inPanel().queryByRole("button", { name: /^New / })).toBeNull()
  })

  it("has no Add for a viewer", async () => {
    const viewer = { ...PROJECT, effective_role: "viewer" as const }
    routeProject(stub, viewer, { networks: [network("n1", "Base case")] })
    render()
    await userEvent.click(rail("Explorer"))
    await button(/base case/i)
    expect(inPanel().queryByRole("button", { name: "Add" })).toBeNull()
  })

  it("has no run section with runs off", async () => {
    await open({ runs: false })
    expect(await button(/^Networks.*2$/)).toBeInTheDocument()
    expect(inPanel().queryByRole("button", { name: /^Runs/ })).toBeNull()
  })

  it("keeps a failed list read in the panel", async () => {
    stub.route("/api/v1/projects/p1/networks", { detail: "Networks are gone" }, 500)
    render()
    await userEvent.click(rail("Explorer"))
    expect(await waitFor(() => inPanel().getByRole("alert"))).toHaveTextContent("Networks are gone")
    expect(await button("Close")).toBeInTheDocument()
  })

  it("counts the search box once every list has loaded, and filters ignoring case", async () => {
    render()
    await userEvent.click(rail("Explorer"))
    await userEvent.click(await button("Filter"))
    const search = () => inPanel().getByRole("textbox", { name: "Search library" })
    await waitFor(() =>
      expect(search().getAttribute("placeholder")).toMatch(/^Search \d+ things?$/),
    )
    await userEvent.type(search(), "WINTER")
    expect(await button(/winter peak/i)).toBeInTheDocument()
    expect(inPanel().queryByRole("button", { name: /base case/i })).toBeNull()
  })

  it("presses All when no kind is selected, and All clears the selection", async () => {
    await open()
    await userEvent.click(await button("Filter"))
    const filters = () => within(inPanel().getByRole("group", { name: "Filter by kind" }))
    expect(filters().getByRole("button", { name: "All", pressed: true })).toBeInTheDocument()
    await userEvent.click(filters().getByRole("button", { name: "Runs", pressed: false }))
    expect(filters().getByRole("button", { name: "All", pressed: false })).toBeInTheDocument()
    expect(inPanel().queryByRole("button", { name: /base case/i })).toBeNull()
    await userEvent.click(filters().getByRole("button", { name: "All" }))
    expect(await button(/base case/i)).toBeInTheDocument()
    expect(filters().getByRole("button", { name: "Runs", pressed: false })).toBeInTheDocument()
  })

  it("offers no kind filter for a kind the server has disabled", async () => {
    await open({ runs: false })
    await userEvent.click(await button("Filter"))
    const filters = within(inPanel().getByRole("group", { name: "Filter by kind" }))
    expect(filters.queryByRole("button", { name: "Runs" })).toBeNull()
    expect(filters.getByRole("button", { name: "Networks" })).toBeInTheDocument()
  })

  it("offers Delete in a row's menu, apart and last", async () => {
    await open()
    const row = await button(/r1/)
    await userEvent.click(within(row).getByRole("button", { name: "Row actions" }))
    const menu = await screen.findByRole("menu")
    const items = within(menu).getAllByRole("menuitem")
    const del = within(menu).getByRole("menuitem", { name: "Delete" })
    expect(del).toHaveAttribute("data-variant", "destructive")
    expect(items.at(-1)).toBe(del)
    expect(del.previousElementSibling).toHaveAttribute("role", "separator")
    await userEvent.click(del)
    expect(useDialogStore.getState().open).toMatchObject({ kind: "delete-run" })
  })

  it("folds older run groups under a header that shows the run and opens it", async () => {
    routeProject(stub, PROJECT, {
      networks: [
        { ...network("ra.nc", "Newer net"), run_id: "r1" },
        { ...network("rb.nc", "Older net"), run_id: "r2" },
      ],
    })
    stub.route("/api/v1/runs/", {
      data: [run("r1", "RUNNING"), run("r2", "COMPLETED")],
      meta: { ...LIST_META, total: 2, count: 2 },
    })
    render()
    await userEvent.click(rail("Explorer"))
    await button("Add")
    const newer = () => inPanel().getByRole("button", { name: /r1\.yaml/, expanded: true })
    await waitFor(() => expect(within(newer()).getByRole("img", { name: "Running" })).toBeVisible())
    const older = inPanel().getByRole("button", { name: /r2\.yaml/, expanded: false })
    expect(inPanel().getByRole("button", { name: /newer net/i })).toBeInTheDocument()
    expect(inPanel().queryByRole("button", { name: /older net/i })).toBeNull()

    await userEvent.click(older)
    expect(older).toHaveAttribute("aria-expanded", "true")
    expect(inPanel().getByRole("button", { name: /older net/i })).toBeInTheDocument()

    await userEvent.pointer({ keys: "[MouseRight]", target: newer() })
    await userEvent.click(await screen.findByRole("menuitem", { name: "Open run" }))
    expect(stageKeys()).toEqual(["run:r1"])
  })

  it("opens a group the user folded when a search matches inside it", async () => {
    routeProject(stub, PROJECT, {
      networks: [{ ...network("ra.nc", "Newer net"), run_id: "r1" }],
    })
    render()
    await userEvent.click(rail("Explorer"))
    await button("Add")
    await userEvent.click(
      await waitFor(() => inPanel().getByRole("button", { name: /r1\.yaml/, expanded: true })),
    )
    expect(inPanel().queryByRole("button", { name: /newer net/i })).toBeNull()
    await userEvent.click(await button("Filter"))
    await userEvent.keyboard("newer")
    expect(await button(/newer net/i)).toBeInTheDocument()
  })

  it("says on a running run's row how far it is and what runs now", async () => {
    stub.route("/api/v1/runs/", {
      data: [{ ...run("r1", "RUNNING"), total_job_count: 12, jobs_finished: 3 }],
      meta: { ...LIST_META, total: 1, count: 1 },
    })
    stub.route("/api/v1/runs/r1/jobs", {
      jobs: [{ ...RUN_JOBS.jobs[0], rule: "solve_network", status: "RUNNING" }],
      rules: [],
      graph_truncated: false,
    })
    await open()
    await waitFor(() =>
      expect(inPanel().getByRole("button", { name: /r1/ })).toHaveTextContent(
        "3 of 12 jobs · solve_network",
      ),
    )
  })

  it("shows a run's age in its short form", async () => {
    stub.route("/api/v1/runs/", {
      data: [{ ...run("r1", "QUEUED"), created_at: new Date().toISOString() }],
      meta: { ...LIST_META, total: 1, count: 1 },
    })
    await open()
    expect(await inPanel().findByText("just now")).toBeInTheDocument()
  })

  it("closes the drawer on a row pick on a phone", async () => {
    window.innerWidth = 500
    render()
    act(() => useShellStore.getState().openDrawer("p1", "explorer"))
    await settled()
    await userEvent.click(await button(/base case/i))
    expect(stageKeys()).toEqual(["network:n1"])
    await waitFor(() => expect(screen.queryByRole("region", { name: "Explorer" })).toBeNull())
  })
})
