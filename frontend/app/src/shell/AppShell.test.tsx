/** The shell frame: the top bar or mobile menu and the routed page. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { DEFAULT_FRAME } from "@/workspace"
import {
  LIST_META,
  PROJECT as BASE_PROJECT,
  renderApp,
  routeProject,
  stubFetch,
} from "@/test/query-harness"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { GlobalPage } from "@/components/global-page"
import { ShellCardHeader, ShellCardPath } from "@/components/ui/shell-card"
import { useLayoutStore } from "@/workspace"
import { isMac } from "@/lib/keys"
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
              <GlobalPage
                width="admin"
                header={
                  <ShellCardHeader>
                    <ShellCardPath segments={["Admin", "Users"]} />
                  </ShellCardHeader>
                }
              >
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

  it("has no rail and no sidebar", () => {
    renderShell()
    expect(screen.queryByRole("navigation", { name: "Rail" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Toggle sidebar" })).not.toBeInTheDocument()
    expect(document.querySelector('[data-slot="sidebar"]')).toBeNull()
  })

  it("shows the title bar with the project switcher on a desktop workspace, and no chat toggle", async () => {
    useLayoutStore.setState({ activeProjectId: "p1" })
    renderShell()
    expect(await screen.findByRole("button", { name: "Switch project" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /chat/i })).not.toBeInTheDocument()
  })

  it("leaves a global page's name to its card header, not the title bar", () => {
    renderGlobal()
    expect(screen.getByText("Admin body")).toBeInTheDocument()
    const bar = document.querySelector('[data-slot="title-bar"]')!
    expect(bar).not.toHaveTextContent("Admin")
  })

  it("renders no dev banner", () => {
    renderGlobal()
    expect(screen.queryByText(/early development/i)).not.toBeInTheDocument()
  })

  it("renders a global page inside one card, its own", () => {
    renderGlobal()
    const card = screen.getByText("Admin body").closest('[data-slot="shell-card"]')
    expect(card).not.toBeNull()
    expect(card?.parentElement?.closest('[data-slot="shell-card"]')).toBeNull()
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

    it("reaches the project switcher and Project settings", async () => {
      useLayoutStore.setState({ activeProjectId: "p1" })
      useDialogStore.setState({ open: null })
      renderShell()

      await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
      await userEvent.click(await screen.findByRole("button", { name: "Project settings" }))
      expect(useDialogStore.getState().open).toEqual({ kind: "edit-project", projectId: "p1" })
    })

    it("has no rail and no menu button", () => {
      renderShell()
      expect(screen.queryByRole("navigation", { name: "Rail" })).not.toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "Menu" })).not.toBeInTheDocument()
    })
  })
})

describe("AppShell composer shortcuts", () => {
  const renderComposer = () => {
    const stub = stubFetch()
    stub.route("/api/v1/projects/", {
      data: [BASE_PROJECT],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    routeProject(stub, BASE_PROJECT)
    stub.route("/api/v1/projects/p1/members", { data: [] })
    return renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route
            path="/projects/:projectId/*"
            element={
              <div data-slot="ai-prompt-input">
                <textarea aria-label="Message" />
              </div>
            }
          />
        </Route>
      </Routes>,
      { route: "/projects/p1", stub },
    )
  }

  it("shows a hidden chat and focuses the composer on Shift+Esc", async () => {
    useLayoutStore.setState({
      activeProjectId: "p1",
      frame: { ...DEFAULT_FRAME, chatHidden: true },
    })
    renderComposer()
    await screen.findByLabelText("Message")
    await userEvent.keyboard("{Shift>}{Escape}{/Shift}")
    expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
    await waitFor(() => expect(screen.getByLabelText("Message")).toHaveFocus())
  })

  it("focuses the composer on / without touching a text field's own slash", async () => {
    useLayoutStore.setState({ activeProjectId: "p1" })
    renderComposer()
    await screen.findByLabelText("Message")
    await userEvent.keyboard("/")
    await waitFor(() => expect(screen.getByLabelText("Message")).toHaveFocus())
    await userEvent.keyboard("/")
    expect(screen.getByLabelText("Message")).toHaveValue("/")
  })
})

describe("AppShell composer shortcuts off the workspace", () => {
  it("leaves / to the browser where no composer is mounted", async () => {
    useLayoutStore.setState({ activeProjectId: null })
    const stub = stubFetch()
    routeProject(stub, BASE_PROJECT)
    stub.route("/api/v1/projects/p1/members", { data: [] })
    renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route path="/projects" element={<div>library</div>} />
        </Route>
      </Routes>,
      { route: "/projects", stub },
    )
    await screen.findByText("library")
    const slash = new KeyboardEvent("keydown", {
      key: "/",
      code: "Slash",
      bubbles: true,
      cancelable: true,
    })
    document.body.dispatchEvent(slash)
    expect(slash.defaultPrevented).toBe(false)
  })
})

describe("AppShell shortcut list", () => {
  beforeEach(() => useDialogStore.setState({ open: null }))
  afterEach(() => useDialogStore.setState({ open: null }))

  it("toggles the shortcut dialog on the list shortcut", async () => {
    useLayoutStore.setState({ activeProjectId: null })
    const stub = stubFetch()
    routeProject(stub, BASE_PROJECT)
    stub.route("/api/v1/projects/p1/members", { data: [] })
    renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route path="/" element={<div>home</div>} />
        </Route>
      </Routes>,
      { stub },
    )
    await screen.findByText("home")
    const mod = isMac ? "{Meta>}/{/Meta}" : "{Control>}/{/Control}"
    await userEvent.keyboard(mod)
    expect(useDialogStore.getState().open).toEqual({ kind: "shortcuts" })
    await userEvent.keyboard(mod)
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("closes the palette when the list shortcut opens the shortcut dialog", async () => {
    useLayoutStore.setState({ activeProjectId: null })
    const stub = stubFetch()
    stub.route("/api/v1/projects/", { data: [], meta: { ...LIST_META, count: 0, total: 0 } })
    renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route path="/" element={<div>home</div>} />
        </Route>
      </Routes>,
      { stub },
    )
    await userEvent.keyboard(isMac ? "{Meta>}k{/Meta}" : "{Control>}k{/Control}")
    await screen.findByPlaceholderText(/search commands/i)
    await userEvent.keyboard(isMac ? "{Meta>}/{/Meta}" : "{Control>}/{/Control}")
    expect(useDialogStore.getState().open).toEqual({ kind: "shortcuts" })
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/search commands/i)).not.toBeInTheDocument(),
    )
  })

  it("leaves another open dialog in place on the list shortcut", async () => {
    useLayoutStore.setState({ activeProjectId: null })
    const stub = stubFetch()
    routeProject(stub, BASE_PROJECT)
    stub.route("/api/v1/projects/p1/members", { data: [] })
    renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route path="/" element={<div>home</div>} />
        </Route>
      </Routes>,
      { stub },
    )
    await screen.findByText("home")
    useDialogStore.setState({ open: { kind: "edit-project", projectId: "p1" } })
    await userEvent.keyboard(isMac ? "{Meta>}/{/Meta}" : "{Control>}/{/Control}")
    expect(useDialogStore.getState().open).toEqual({ kind: "edit-project", projectId: "p1" })
  })
})
