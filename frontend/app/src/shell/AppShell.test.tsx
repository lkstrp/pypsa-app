/** The shell frame around the routed page, with the rail or the phone bar. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useNavigate, type NavigateFunction } from "react-router"
import { AssistantColumn, useActiveSessions } from "@/features/assistant"
import { DEFAULT_FRAME } from "@/workspace"
import {
  LIST_META,
  NETWORK_ENTRY,
  PROJECT as BASE_PROJECT,
  renderApp,
  routeAuth,
  routeProject,
  stubFetch,
} from "@/test/query-harness"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { GlobalPage } from "@/components/global-page"
import { ShellCardHeader, ShellCardPath } from "@/components/ui/shell-card"
import { openTab, useLayoutStore } from "@/workspace"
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
  useDialogStore.setState({ open: null })
})

describe("AppShell chrome", () => {
  const renderShell = () => {
    const stub = stubFetch()
    stub.route("/api/v1/projects/", {
      data: [BASE_PROJECT],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    routeProject(stub, BASE_PROJECT)
    return Object.assign(
      renderApp(
        <Routes>
          <Route element={<AppShell />}>
            <Route path="/projects/:projectId/*" element={null} />
          </Route>
        </Routes>,
        { route: "/projects/p1", stub },
      ),
      { stub },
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

  it("has a rail, but no chat toggle or sidebar where no workspace mounted", () => {
    useLayoutStore.setState({ activeProjectId: null })
    renderShell()
    expect(screen.queryByRole("button", { name: /(show|hide) chat/i })).not.toBeInTheDocument()
    expect(screen.getByRole("navigation", { name: "Rail" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Toggle sidebar" })).not.toBeInTheDocument()
    expect(document.querySelector('[data-slot="sidebar"]')).toBeNull()
  })

  it("shows the project switcher on a desktop workspace, and no chat or stage toggle", async () => {
    useLayoutStore.setState({ activeProjectId: "p1" })
    renderShell()
    expect(await screen.findByRole("button", { name: "Switch project" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /(show|hide) chat/i })).not.toBeInTheDocument()
    expect(
      screen.queryByRole("button", { name: /show (assistant|stage)/i }),
    ).not.toBeInTheDocument()
  })

  it("renders a global page inside one card, its own, with no banner", () => {
    renderGlobal()
    const card = screen.getByText("Admin body").closest('[data-slot="shell-card"]')
    expect(card).not.toBeNull()
    expect(card?.parentElement?.closest('[data-slot="shell-card"]')).toBeNull()
    expect(screen.queryByText(/early development/i)).not.toBeInTheDocument()
  })

  describe("on mobile", () => {
    const width = window.innerWidth
    beforeEach(() => {
      window.innerWidth = 500
    })
    afterEach(() => {
      window.innerWidth = width
    })

    it("keeps the place switch, reaches Project settings and has no rail while the drawer is shut", async () => {
      useLayoutStore.setState({ activeProjectId: "p1" })
      useDialogStore.setState({ open: null })
      const { stub } = renderShell()
      // The drawer opens on the Chats view, which lists the sessions.
      stub.route("/api/v1/agent/sessions/", [])
      expect(screen.getByRole("group", { name: "Show" })).toBeInTheDocument()
      expect(screen.queryByRole("navigation", { name: "Rail" })).not.toBeInTheDocument()

      await userEvent.click(screen.getByRole("button", { name: "Open sidebar" }))
      await userEvent.click(await screen.findByRole("button", { name: "Switch project" }))
      await userEvent.click(await screen.findByRole("button", { name: "Project settings" }))
      expect(useDialogStore.getState().open).toEqual({ kind: "edit-project", projectId: "p1" })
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
    expect(useDialogStore.getState().open).toBeNull()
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
    opener = false,
    networks,
  }: {
    sessions?: typeof SESSIONS
    role?: (typeof BASE_PROJECT)["effective_role"]
    column?: boolean
    opener?: boolean
    networks?: (typeof NETWORK_ENTRY)[]
  } = {}) => {
    const stub = stubFetch()
    const project = { ...BASE_PROJECT, effective_role: role }
    stub.route("/api/v1/projects/", {
      data: [project],
      meta: { ...LIST_META, count: 1, total: 1 },
    })
    routeProject(stub, project, { networks })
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
    const open = <button onClick={() => useShellStore.getState().openDrawer("p1")}>Opener</button>
    renderApp(
      <Routes>
        <Route element={<AppShell />}>
          <Route
            path="/projects/:projectId/*"
            element={column ? <AssistantColumn projectId="p1" /> : opener ? open : null}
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

  describe("on a phone", () => {
    beforeEach(() => {
      window.innerWidth = 390
    })

    const drawer = () => screen.queryByRole("dialog", { name: "Sidebar" })
    const findDrawer = () => screen.findByRole("dialog", { name: "Sidebar" })
    const rail = () => within(within(drawer()!).getByRole("navigation", { name: "Rail" }))
    const open = () => act(() => useShellStore.getState().openDrawer("p1"))
    const closed = () => waitFor(() => expect(drawer()).toBeNull())

    it("keeps the drawer closed over a remembered desktop view", () => {
      useShellStore.setState({ views: { p1: "chats" } })
      renderChats()
      expect(drawer()).toBeNull()
      expect(screen.queryByRole("region", { name: "Chats" })).toBeNull()
    })

    it("opens the sidebar with Chats when nothing is remembered", async () => {
      renderChats()
      open()
      await findDrawer()
      await row(/Baseline costs/)
      expect(rail().getByRole("button", { name: "Chats" })).toHaveAttribute("aria-expanded", "true")
    })

    it("opens with the view last open beside the rail, though closed there", async () => {
      useShellStore.getState().openView("p1", "explorer")
      useShellStore.getState().closeView("p1")
      renderChats()
      open()
      await findDrawer()
      expect(await screen.findByRole("region", { name: "Explorer" })).toBeInTheDocument()
    })

    it("switches the view from a rail icon and remembers it", async () => {
      renderChats()
      open()
      await findDrawer()
      await userEvent.click(rail().getByRole("button", { name: "Explorer" }))
      expect(await screen.findByRole("region", { name: "Explorer" })).toBeInTheDocument()
      expect(screen.queryByRole("region", { name: "Chats" })).toBeNull()
      await userEvent.click(rail().getByRole("button", { name: "Explorer" }))
      expect(screen.getByRole("region", { name: "Explorer" })).toBeInTheDocument()
      expect(useShellStore.getState().lastViews).toEqual({ p1: "explorer" })
      expect(useShellStore.getState().views).toEqual({})
    })

    it("closes on a chat row and switches the chat", async () => {
      renderChats()
      open()
      await findDrawer()
      await userEvent.click(await row(/Baseline costs/))
      expect(useActiveSessions.getState().activeSessions.p1).toBe("s1")
      await closed()
    })

    it("closes on an Explorer row", async () => {
      renderChats({ networks: [NETWORK_ENTRY] })
      act(() => useShellStore.getState().openDrawer("p1", "explorer"))
      await userEvent.click(await screen.findByRole("button", { name: /^base/ }))
      await closed()
    })

    it("closes on the current project's row", async () => {
      renderChats()
      open()
      await findDrawer()
      await userEvent.click(rail().getByRole("button", { name: "Switch project" }))
      const rows = await screen.findAllByRole("button", {
        name: new RegExp(BASE_PROJECT.name),
      })
      await userEvent.click(rows.find((r) => r.getAttribute("aria-current") === "true")!)
      await closed()
    })

    it("closes on Project settings, which opens its dialog", async () => {
      renderChats()
      open()
      await findDrawer()
      await userEvent.click(rail().getByRole("button", { name: "Switch project" }))
      await userEvent.click(await screen.findByRole("button", { name: "Project settings" }))
      expect(useDialogStore.getState().open).toEqual({ kind: "edit-project", projectId: "p1" })
      await closed()
    })

    it("closes on Search, leaving focus in the palette", async () => {
      renderChats()
      open()
      await findDrawer()
      await userEvent.click(rail().getByRole("button", { name: "Search and commands" }))
      const input = await screen.findByPlaceholderText(/search commands/i)
      await closed()
      await waitFor(() => expect(input).toHaveFocus())
    })

    it("closes on Escape and returns focus to the opener", async () => {
      renderChats({ opener: true })
      await userEvent.click(screen.getByRole("button", { name: "Opener" }))
      const dialog = await findDrawer()
      await waitFor(() => expect(dialog).toContainElement(document.activeElement as HTMLElement))
      await userEvent.keyboard("{Escape}")
      await closed()
      await waitFor(() => expect(screen.getByRole("button", { name: "Opener" })).toHaveFocus())
    })

    it("closes from the view's Close button", async () => {
      renderChats()
      open()
      await findDrawer()
      await userEvent.click(within(panel()).getByRole("button", { name: "Close" }))
      await closed()
    })

    it("keeps a drawer opened while the project is still activating", async () => {
      useLayoutStore.setState({ activeProjectId: null })
      renderChats()
      open()
      await findDrawer()
      act(() => useLayoutStore.setState({ activeProjectId: "p1" }))
      expect(drawer()).not.toBeNull()
    })

    it("forgets the drawer on crossing to md", async () => {
      renderChats()
      open()
      await findDrawer()
      act(() => {
        window.innerWidth = 1024
        mediaListeners.forEach((listener) => listener())
      })
      expect(useShellStore.getState().drawerOpen).toBe(false)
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
    expect(useShellStore.getState().drawerOpen).toBe(false)
  })

  it("opens the Explorer drawer on a phone, leaving the desktop view closed", async () => {
    window.innerWidth = 500
    renderLink("/projects/p1/library/")
    expect(await explorer()).toBeInTheDocument()
    expect(useShellStore.getState().views).toEqual({})
  })

  it("keeps the drawer a link opens on the way into another project", async () => {
    window.innerWidth = 500
    renderLink("/projects/p2")
    await act(async () => {
      await router.navigate("/projects/p1/activity/")
    })
    expect(await explorer()).toBeInTheDocument()
    expect(useShellStore.getState().drawerOpen).toBe(true)
  })

  it("keeps the drawer open while the layout rewrites the path", async () => {
    window.innerWidth = 390
    renderLink("/projects/p1/activity/")
    await explorer()
    act(() => openTab({ kind: "home", projectId: "p1" }))
    await waitFor(() => expect(useLayoutStore.getState().projects.p1).toBeDefined())
    expect(screen.getByRole("dialog", { name: "Sidebar" })).toBeInTheDocument()
  })
})
