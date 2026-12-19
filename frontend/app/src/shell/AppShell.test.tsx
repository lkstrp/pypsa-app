/** The shell frame: the rail or mobile menu, the title bar and the routed page. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import {
  LIST_META,
  PROJECT as BASE_PROJECT,
  renderApp,
  routeProject,
  stubFetch,
} from "@/test/query-harness"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { GlobalPage } from "@/components/global-page"
import { useLayoutStore } from "@/workspace"
import { useDialogStore } from "@/lib/stores/dialogs"
import { useShellStore } from "./store"
import { AppShell } from "./AppShell"

beforeEach(() => {
  useLayoutStore.setState({ activeProjectId: null })
  useShellStore.setState(useShellStore.getInitialState())
})

describe("AppShell chat toggle", () => {
  const renderShell = () => {
    const stub = stubFetch()
    stub.route("/api/v1/projects/", {
      data: [BASE_PROJECT],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    routeProject(stub, BASE_PROJECT)
    return renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route path="/projects/:projectId/*" element={null} />
        </Route>
      </Routes>,
      { route: "/projects/p1", stub },
    )
  }

  const renderGlobal = () => {
    const stub = stubFetch()
    stub.route("/api/v1/projects/", { data: [], meta: { ...LIST_META, count: 0, total: 0 } })
    return renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route
            path="admin/:resource"
            element={
              <GlobalPage width="admin">
                <p>Admin body</p>
              </GlobalPage>
            }
          />
        </Route>
      </Routes>,
      { route: "/admin/users", stub },
    )
  }

  it("shows no chat toggle on a project route whose workspace never mounted (404)", () => {
    useLayoutStore.setState({ activeProjectId: null })
    renderShell()
    expect(screen.queryByRole("button", { name: /chat/i })).not.toBeInTheDocument()
  })

  it("mounts the command palette inside the shell", async () => {
    renderShell()
    await userEvent.keyboard("{Control>}k{/Control}")
    expect(await screen.findByPlaceholderText(/search commands/i)).toBeInTheDocument()
  })

  it("shows the rail beside the page and no sidebar", () => {
    renderShell()
    expect(screen.getByRole("navigation", { name: "Rail" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Toggle sidebar" })).not.toBeInTheDocument()
    expect(document.querySelector('[data-slot="sidebar"]')).toBeNull()
  })

  it("shows the title bar with the project switcher on a desktop workspace, and no chat toggle", async () => {
    useLayoutStore.setState({ activeProjectId: "p1" })
    renderShell()
    expect(await screen.findByRole("button", { name: "Switch project" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /chat/i })).not.toBeInTheDocument()
  })

  it("names a global page in the title bar", () => {
    renderGlobal()
    expect(screen.getByRole("heading", { name: "Admin" })).toBeInTheDocument()
    expect(screen.queryByText("All projects")).not.toBeInTheDocument()
  })

  it("renders no dev banner", () => {
    renderGlobal()
    expect(screen.queryByText(/early development/i)).not.toBeInTheDocument()
  })

  it("renders a global page inside one card, its own", () => {
    renderGlobal()
    const card = screen.getByText("Admin body").closest('[data-slot="card"]')
    expect(card).not.toBeNull()
    expect(card?.parentElement?.closest('[data-slot="card"]')).toBeNull()
  })

  it("closes an open flyout on a global page", () => {
    useShellStore.setState({ flyout: "library" })
    useLayoutStore.setState({ activeProjectId: null })
    const stub = stubFetch()
    stub.route("/api/v1/projects/", { data: [], meta: { ...LIST_META, count: 0, total: 0 } })
    renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route path="projects" element={null} />
        </Route>
      </Routes>,
      { route: "/projects", stub },
    )
    expect(useShellStore.getState().flyout).toBeNull()
  })

  it("renders no stage/assistant toggle on a desktop workspace", () => {
    useLayoutStore.setState({ activeProjectId: "p1" })
    renderShell()
    expect(
      screen.queryByRole("button", { name: /show (assistant|stage)/i }),
    ).not.toBeInTheDocument()
  })

  describe("on mobile", () => {
    const width = window.innerWidth
    beforeEach(() => {
      window.innerWidth = 500
    })
    afterEach(() => {
      window.innerWidth = width
    })

    it("keeps the assistant toggle in the title bar on a workspace", () => {
      useLayoutStore.setState({ activeProjectId: "p1" })
      renderShell()
      expect(screen.getByRole("button", { name: "Show assistant" })).toBeInTheDocument()
    })

    it("reaches the project switcher and Project settings beside the menu button", async () => {
      useLayoutStore.setState({ activeProjectId: "p1" })
      useDialogStore.setState({ open: null })
      renderShell()
      expect(screen.getByRole("button", { name: "Menu" })).toBeInTheDocument()

      await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
      await userEvent.click(await screen.findByRole("button", { name: "Project settings" }))
      expect(useDialogStore.getState().open).toEqual({ kind: "edit-project", projectId: "p1" })
    })

    it("swaps the rail for the menu button", () => {
      renderShell()
      expect(screen.queryByRole("navigation", { name: "Rail" })).not.toBeInTheDocument()
      expect(screen.getByRole("button", { name: "Menu" })).toBeInTheDocument()
    })
  })
})
