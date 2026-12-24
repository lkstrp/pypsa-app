/** The shell frame around the routed page, with the rail or the phone top bar. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useNavigate, type NavigateFunction } from "react-router"
import { AssistantColumn, useActiveSessions } from "@/features/assistant"
import { DEFAULT_FRAME } from "@/workspace"
import {
  LIST_META,
  PROJECT as BASE_PROJECT,
  renderApp,
  routeAuth,
  routeProject,
  stubFetch,
} from "@/test/query-harness"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { GlobalPage } from "@/components/global-page"
import { ShellCardHeader, ShellCardPath } from "@/components/ui/shell-card"
import { useLayoutStore } from "@/workspace"
import { isMac } from "@/lib/keys"
import { useDialogStore } from "@/lib/stores/dialogs"
import type { components } from "@/lib/api/schema"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { useShellStore } from "./store"
import { UrlSync } from "@/workspace/UrlSync"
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
    expect(screen.queryByRole("button", { name: /(show|hide) chat/i })).not.toBeInTheDocument()
  })

  it("mounts the command palette inside the shell", async () => {
    renderShell()
    await userEvent.keyboard("{Control>}k{/Control}")
    expect(await screen.findByPlaceholderText(/search commands/i)).toBeInTheDocument()
  })

  it("has a rail and no sidebar", () => {
    renderShell()
    expect(screen.getByRole("navigation", { name: "Rail" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Toggle sidebar" })).not.toBeInTheDocument()
    expect(document.querySelector('[data-slot="sidebar"]')).toBeNull()
  })

  it("shows the project switcher on a desktop workspace, and no chat toggle", async () => {
    useLayoutStore.setState({ activeProjectId: "p1" })
    renderShell()
    expect(await screen.findByRole("button", { name: "Switch project" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /(show|hide) chat/i })).not.toBeInTheDocument()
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

describe("AppShell Chats view", () => {
  const session = (id: string, name: string, running = false) => ({
    id,
    name,
    node_models: {},
    agent_models: [],
    project_id: "p1",
    created_at: "2025-01-01T00:00:00Z",
    updated_at: "2025-01-01T00:00:00Z",
    running,
  })
  const SESSIONS = [session("s2", "Grid expansion", true), session("s1", "Baseline costs")]
  const width = window.innerWidth
  const matchMedia = window.matchMedia
  const mediaListeners = new Set<() => void>()

  beforeEach(() => {
    useLayoutStore.setState({ activeProjectId: "p1", frame: { ...DEFAULT_FRAME } })
    useActiveSessions.setState({ activeSessions: {}, pendingMessage: {} })
    ScriptedEventSource.reset()
    vi.stubGlobal("EventSource", ScriptedEventSource)
    window.matchMedia = (query: string) => ({
      ...matchMedia(query),
      addEventListener: (_: string, listener: unknown) =>
        mediaListeners.add(listener as () => void),
      removeEventListener: (_: string, listener: unknown) =>
        mediaListeners.delete(listener as () => void),
    })
  })

  afterEach(() => {
    window.innerWidth = width
    window.matchMedia = matchMedia
    mediaListeners.clear()
    vi.unstubAllGlobals()
  })

  const renderChats = ({
    sessions = SESSIONS,
    role = "owner" as const,
    column = false,
  }: {
    sessions?: typeof SESSIONS
    role?: (typeof BASE_PROJECT)["effective_role"]
    column?: boolean
  } = {}) => {
    const stub = stubFetch()
    const project = { ...BASE_PROJECT, effective_role: role }
    stub.route("/api/v1/projects/", {
      data: [project],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    routeProject(stub, project)
    stub.route("/api/v1/agent/sessions/", sessions)
    for (const s of sessions) {
      const view: components["schemas"]["AgentSessionView"] = {
        ...s,
        seq: "0",
        monitors: [],
        messages: [],
        cost: { amount: 0, currency: "EUR", unpriced: [] },
      }
      stub.route(`/api/v1/agent/sessions/${s.id}`, view, 200)
    }
    routeAuth(stub, { version: { agent: "ready", pixi_available: true } })
    renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route
            path="/projects/:projectId/*"
            element={column ? <AssistantColumn projectId="p1" /> : null}
          />
        </Route>
      </Routes>,
      { route: "/projects/p1", stub },
    )
  }

  const panel = () => screen.getByRole("region", { name: "Chats" })
  // The loading stand-in is a region of the same name, so look the panel up again on each retry.
  const row = (name: RegExp) => waitFor(() => within(panel()).getByRole("button", { name }))
  const openFromRail = () =>
    userEvent.click(
      within(screen.getByRole("navigation", { name: "Rail" })).getByRole("button", {
        name: "Chats",
      }),
    )

  it("lists the sessions in server order and marks the current chat", async () => {
    renderChats()
    await openFromRail()
    await row(/Grid expansion/)
    const rows = within(panel()).getAllByRole("button", { name: /ago/ })
    expect(rows[0]).toHaveAccessibleName(/Grid expansion/)
    expect(rows[1]).toHaveAccessibleName(/Baseline costs/)
    expect(rows[0]).toHaveAttribute("aria-current", "true")
    expect(rows[1]).not.toHaveAttribute("aria-current")
  })

  it("shows the indicator on a running chat only", async () => {
    renderChats()
    await openFromRail()
    expect(within(await row(/Grid expansion/)).getByRole("img", { name: "Running" })).toBeVisible()
    expect(within(await row(/Baseline costs/)).queryByRole("img", { name: "Running" })).toBeNull()
  })

  it("switches the chat on a pick, shows a hidden chat and stays open", async () => {
    useLayoutStore.setState({ frame: { ...DEFAULT_FRAME, chatHidden: true } })
    renderChats()
    await openFromRail()
    await userEvent.click(await row(/Baseline costs/))
    expect(useActiveSessions.getState().activeSessions.p1).toBe("s1")
    expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
    expect(await row(/Baseline costs/)).toHaveAttribute("aria-current", "true")
  })

  it("shows the composer for New chat, with no row current", async () => {
    renderChats({ column: true })
    await openFromRail()
    await screen.findByRole("button", { name: "New conversation" })
    await userEvent.click(within(panel()).getByRole("button", { name: "New chat" }))
    // The open chat's header offers a new one; the composer's does not.
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "New conversation" })).toBeNull(),
    )
    expect(screen.getByRole("textbox")).toBeInTheDocument()
    expect(panel().querySelector("[aria-current]")).toBeNull()
  })

  it("does not let a viewer start a chat", async () => {
    renderChats({ role: "viewer" })
    await openFromRail()
    await row(/Baseline costs/)
    await waitFor(() =>
      expect(within(panel()).getByRole("button", { name: "New chat" })).toBeDisabled(),
    )
  })

  it("says when there are no chats", async () => {
    renderChats({ sessions: [] })
    await openFromRail()
    expect(await within(panel()).findByText("No chats yet")).toBeInTheDocument()
  })

  describe("below md", () => {
    beforeEach(() => {
      window.innerWidth = 500
    })
    const openSheet = () => act(() => useShellStore.getState().setSheetView("chats"))

    it("keeps the remembered desktop view closed", () => {
      useShellStore.setState({ views: { p1: "chats" } })
      renderChats()
      expect(screen.queryByRole("region", { name: "Chats" })).toBeNull()
    })

    it("closes the sheet on a pick", async () => {
      renderChats()
      openSheet()
      await screen.findByRole("region", { name: "Chats" })
      await userEvent.click(await row(/Baseline costs/))
      expect(useActiveSessions.getState().activeSessions.p1).toBe("s1")
      await waitFor(() => expect(screen.queryByRole("region", { name: "Chats" })).toBeNull())
      expect(useShellStore.getState().sheetView).toBeNull()
    })

    it("closes the sheet from its Close button", async () => {
      renderChats()
      openSheet()
      await screen.findByRole("region", { name: "Chats" })
      await userEvent.click(within(panel()).getByRole("button", { name: "Close" }))
      expect(useShellStore.getState().sheetView).toBeNull()
    })

    it("keeps a sheet opened while the project is still activating", async () => {
      useLayoutStore.setState({ activeProjectId: null })
      renderChats()
      openSheet()
      await screen.findByRole("region", { name: "Chats" })
      act(() => useLayoutStore.setState({ activeProjectId: "p1" }))
      expect(useShellStore.getState().sheetView).toBe("chats")
    })

    it("forgets the sheet on crossing to md", async () => {
      renderChats()
      openSheet()
      await screen.findByRole("region", { name: "Chats" })
      act(() => {
        window.innerWidth = 1024
        mediaListeners.forEach((listener) => listener())
      })
      expect(useShellStore.getState().sheetView).toBeNull()
    })
  })
})

describe("AppShell retired layout links", () => {
  const width = window.innerWidth
  afterEach(() => {
    window.innerWidth = width
  })

  const router = {} as { navigate: NavigateFunction }
  function Probe() {
    router.navigate = useNavigate()
    return null
  }

  const renderLink = (route: string) => {
    const stub = stubFetch()
    stub.route("/api/v1/projects/", {
      data: [BASE_PROJECT],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    routeProject(stub, BASE_PROJECT)
    routeProject(stub, { ...BASE_PROJECT, id: "p2" })
    renderApp(
      <>
        <Probe />
        <Routes>
          <Route element={<AppShell />}>
            <Route path="/projects/:projectId/*" element={<UrlSync />} />
          </Route>
        </Routes>
      </>,
      { route, stub },
    )
  }
  const explorer = () => screen.findByRole("region", { name: "Explorer" })

  it("opens the Explorer view beside the rail", async () => {
    renderLink("/projects/p1#v2/lib.")
    expect(await explorer()).toBeInTheDocument()
    expect(useShellStore.getState().sheetView).toBeNull()
  })

  it("opens the Explorer sheet below md, leaving the desktop view closed", async () => {
    window.innerWidth = 500
    renderLink("/projects/p1/library/")
    expect(await explorer()).toBeInTheDocument()
    expect(useShellStore.getState().views).toEqual({})
  })

  it("keeps the sheet a link opens on the way into another project", async () => {
    window.innerWidth = 500
    renderLink("/projects/p2")
    await act(async () => {
      await router.navigate("/projects/p1/activity/")
    })
    expect(await explorer()).toBeInTheDocument()
    expect(useShellStore.getState().sheetView).toBe("explorer")
  })
})
