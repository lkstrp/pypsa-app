/**
 * The workspace frame: the stage and the assistant column side by side on
 * desktop, always, with no hide control, and a one-at-a-time swap below md
 * driven by the mobile view. Opening a tab brings the stage forward on mobile,
 * and the persisted desktop chat preference of old layouts is ignored.
 */
import { useShellStore } from "@/shell/store"
import { useState } from "react"
import { Route, Routes } from "react-router"
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { Stage } from "./stage"
import { useAuth } from "@/lib/stores/auth"
import {
  editorTabStrip,
  EMPTY_MAP_GEO,
  EMPTY_MAP_SOURCES,
  NETWORK_ENTRY,
  LIST_META,
  PROJECT,
  renderApp,
  routeProject,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { openTab as openTabDoor } from "./actions"
import { DEFAULT_FRAME, type FrameState } from "./layout/persistence"
import { activeSlice, inspectorOpen, useLayoutStore } from "./layout/store"
import { rendererOf } from "./registry"
import { isMac } from "@/lib/keys"
import { ShortcutHost } from "@/lib/shortcuts/dispatch"
import { useNetworkDetail } from "@/lib/api/queries"

const setFrame = (patch: Partial<FrameState>) =>
  useLayoutStore.setState((s) => ({ frame: { ...s.frame, ...patch } }))
import { ChatToggle } from "./ChatToggle"
import { WorkspaceFrame } from "./WorkspaceFrame"
import WorkspaceShell from "./WorkspaceShell"

// A store, so a test can flip the breakpoint and re-render the frame.
const mobileFlag = vi.hoisted(() => {
  let value = false
  const listeners = new Set<() => void>()
  return {
    get: () => value,
    set: (v: boolean) => {
      value = v
      listeners.forEach((l) => l())
    },
    subscribe: (l: () => void) => {
      listeners.add(l)
      return () => listeners.delete(l)
    },
  }
})

vi.mock("@/lib/hooks/use-mobile", async () => {
  const { useSyncExternalStore } = await import("react")
  return {
    useIsMobile: () => useSyncExternalStore(mobileFlag.subscribe, mobileFlag.get),
    isMobileViewport: () => mobileFlag.get(),
  }
})

const setMobile = (v: boolean) => act(() => mobileFlag.set(v))

let onLayoutChange: ((l: Record<string, number>) => void) | undefined
let onLayoutChanged:
  | ((l: Record<string, number>, meta?: { isUserInteraction: boolean }) => void)
  | undefined
let collapsed = false
const panelApi = {
  collapse: vi.fn(() => {
    collapsed = true
  }),
  isCollapsed: () => collapsed,
}
const groupApi = {
  setLayout: vi.fn(),
  getLayout: () => ({ assistant: 28, "editor-area": 72 }),
}

vi.mock("@/components/ui/resizable", async () => {
  const { useEffect } = await import("react")
  return {
    ResizablePanelGroup: ({
      defaultLayout,
      className,
      onLayoutChange: onChange,
      onLayoutChanged: onChanged,
      groupRef,
      children,
    }: {
      defaultLayout?: unknown
      className?: string
      onLayoutChange?: (l: Record<string, number>) => void
      onLayoutChanged?: (l: Record<string, number>, meta: { isUserInteraction: boolean }) => void
      groupRef?: { current: unknown }
      children?: React.ReactNode
    }) => {
      onLayoutChange = onChange
      onLayoutChanged = onChanged && ((l, meta = { isUserInteraction: true }) => onChanged(l, meta))
      if (groupRef) groupRef.current = groupApi
      return (
        <div
          data-testid="panel-group"
          data-default-layout={JSON.stringify(defaultLayout)}
          className={className}
        >
          {children}
        </div>
      )
    },
    ResizablePanel: ({
      id,
      defaultSize,
      minSize,
      maxSize,
      panelRef,
      inert,
      className,
      children,
    }: {
      id?: string
      defaultSize?: string
      minSize?: string
      maxSize?: string
      panelRef?: { current: unknown }
      inert?: boolean
      className?: string
      children?: React.ReactNode
    }) => {
      useEffect(() => {
        if (id === "assistant" && panelRef) panelRef.current = panelApi
      }, [id, panelRef])
      return (
        <div
          data-testid={id}
          data-default-size={defaultSize}
          data-min-size={minSize}
          data-max-size={maxSize}
          inert={inert}
          className={className}
        >
          {children}
        </div>
      )
    },
    ResizableHandle: ({
      withHandle,
      "aria-label": label,
      children,
    }: {
      withHandle?: boolean
      "aria-label"?: string
      children?: React.ReactNode
    }) => (
      <div data-testid="resize-handle" data-with-handle={String(!!withHandle)} aria-label={label}>
        {children}
      </div>
    ),
  }
})

let fetchStub: FetchStub

beforeEach(() => {
  mobileFlag.set(false)
  onLayoutChange = undefined
  onLayoutChanged = undefined
  collapsed = false
  panelApi.collapse.mockClear()
  groupApi.setLayout.mockClear()
  fetchStub = stubFetch()
  routeProject(fetchStub, {
    ...PROJECT,
    id: "A",
    name: "Alpha",
    effective_role: "owner",
  })
  fetchStub.route("/api/v1/projects/", {
    data: [],
    meta: { ...LIST_META, limit: 100 },
  })
  fetchStub.route("/api/v1/projects/A/documents", [])
  // The network tabs the tests open mount the real network pane.
  fetchStub.route("/api/v1/projects/A/networks/detail", {
    ...NETWORK_ENTRY,
    effective_role: "owner",
  })
  fetchStub.route("/api/v1/projects/A/networks/map", EMPTY_MAP_GEO)
  fetchStub.route("/api/v1/projects/A/networks/map/sources", EMPTY_MAP_SOURCES)
  // A network tab opens on Results: an empty board for it to read.
  fetchStub.route("/api/v1/projects/A/boards/results", {
    scope_kind: "results",
    scope_id: NETWORK_ENTRY.path,
    name: NETWORK_ENTRY.name,
    version: "v1",
    figures: [],
    hidden: [],
    skipped: [],
    missing: [],
  })
  fetchStub.route("/api/v1/projects/A/networks/components/Carrier", {
    columns: [],
    attributes: {},
    component: "Carrier",
    data: [],
    dtypes: {},
    index: [],
    limit: 50,
    offset: 0,
    total: 0,
  })
  useLayoutStore.setState({
    projects: {},
    activeProjectId: null,
    frame: { ...DEFAULT_FRAME },
  })
  useLayoutStore.getState().setActiveProject("A")
})

/** A column with state of its own, standing in for the draft a remount would lose. */
function ChatStub() {
  const [draft, setDraft] = useState("")
  return (
    <div data-testid="chat-pane">
      <input aria-label="draft" value={draft} onChange={(e) => setDraft(e.target.value)} />
    </div>
  )
}

/** Visible once auth has resolved with the agent ready, so absence checks can wait. */
function AgentProbe() {
  const { agent } = useAuth()
  return agent === "ready" ? <div data-testid="agent-on" /> : null
}

type AgentState = "unconfigured" | "ready"

const HOME = <div data-testid="home">Home</div>

const renderFrame = ({
  chat = true,
  agent = "ready" as AgentState,
  path = "/projects/A",
  toggle = false,
}: {
  chat?: boolean
  agent?: AgentState
  path?: string
  toggle?: boolean
} = {}) =>
  renderApp(
    <>
      <ShortcutHost />
      <AgentProbe />
      {toggle && <ChatToggle />}
      <WorkspaceFrame assistant={chat ? <ChatStub /> : undefined}>
        <Stage empty={HOME} />
      </WorkspaceFrame>
    </>,
    { route: path, stub: fetchStub, auth: { version: { agent } } },
  )

const chat = () => screen.queryByTestId("chat-pane")
const draftBox = () => screen.getByLabelText("draft") as HTMLInputElement
const openTab = () =>
  useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: "A" })
const openSecondTab = () => openTabDoor({ kind: "network", path: "n2", projectId: "A" })
const closeTab = () => useLayoutStore.getState().close({ kind: "network", id: "n1" })

describe("WorkspaceFrame on desktop", () => {
  it("shows the empty-stage content in its own card", async () => {
    renderFrame()

    const home = await screen.findByTestId("home")
    expect(home).toBeVisible()
    expect(home.closest("[data-empty-stage]")).toBeInTheDocument()
  })

  it("shows the column beside the empty stage's Home, with no handle collapsing it", async () => {
    renderFrame()

    expect(await screen.findByTestId("chat-pane")).toBeVisible()
    expect(screen.getByTestId("home")).toBeInTheDocument()
    expect(document.querySelector("[data-group-id]")).toBeNull()
    expect(screen.getByTestId("resize-handle")).toBeInTheDocument()
  })

  it("shows the column with tabs open and has no hide control", async () => {
    renderFrame({ toggle: true })
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    expect(chat()).toBeVisible()
    expect(
      screen.queryByRole("button", {
        name: /(hide|show) (chat|assistant|stage)/i,
      }),
    ).toBeNull()
    expect(screen.queryByTestId("home")).not.toBeInTheDocument()
  })

  it("sizes the column 28% by default, 300px to 45%, and the stage with a floor", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")

    const panel = screen.getByTestId("assistant")
    expect(panel).toHaveAttribute("data-default-size", "28%")
    expect(panel).toHaveAttribute("data-min-size", "300px")
    expect(panel).toHaveAttribute("data-max-size", "45%")
    expect(screen.getByTestId("editor-area")).toHaveAttribute("data-min-size", "30%")
  })

  it("renders the handle without a grip", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")

    expect(screen.getByTestId("resize-handle")).toHaveAttribute("data-with-handle", "false")
  })

  it("opening the first tab swaps Home for a group and keeps the column's DOM node", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    const box = draftBox()
    await userEvent.type(box, "half-typed")

    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    expect(screen.queryByTestId("home")).not.toBeInTheDocument()
    expect(draftBox()).toBe(box)
    expect(box).toHaveValue("half-typed")

    act(() => closeTab())
    expect(await screen.findByTestId("home")).toBeInTheDocument()
    expect(draftBox()).toBe(box)
  })

  it("shows the empty stage without a column outside a project route's assistant", async () => {
    renderFrame({ chat: false, path: "/reports" })

    expect(await screen.findByTestId("home")).toBeInTheDocument()
    expect(chat()).not.toBeInTheDocument()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("discards sizes persisted under the old surface key but keeps the new one", async () => {
    setFrame({ sizes: { workspace: { sizes: [30, 70] } } })
    renderFrame()
    await screen.findByTestId("chat-pane")

    expect(await screen.findByTestId("panel-group")).not.toHaveAttribute("data-default-layout")
  })

  it("carries sizes persisted under the surface key", async () => {
    const layout = { sizes: [40, 60] }
    setFrame({ sizes: { "workspace-split": layout } })
    renderFrame()
    await screen.findByTestId("chat-pane")

    expect(await screen.findByTestId("panel-group")).toHaveAttribute(
      "data-default-layout",
      JSON.stringify(layout),
    )
  })

  it("persists a two-panel layout but never a lone panel's", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")

    const split = { assistant: 28, "editor-area": 72 }
    act(() => onLayoutChanged?.(split))
    expect(useLayoutStore.getState().frame.sizes["workspace-split"]).toEqual(split)

    act(() => onLayoutChanged?.({ "editor-area": 100 }))
    act(() => onLayoutChanged?.({ assistant: 100 }))
    expect(useLayoutStore.getState().frame.sizes["workspace-split"]).toEqual(split)
  })

  it("puts the column before the stage", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")

    const order = screen
      .getByTestId("assistant")
      .compareDocumentPosition(screen.getByTestId("editor-area"))
    expect(order & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(
      screen
        .getByTestId("resize-handle")
        .compareDocumentPosition(screen.getByTestId("editor-area")) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    expect(
      screen.getByTestId("assistant").compareDocumentPosition(screen.getByTestId("resize-handle")) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
  })

  it("writes neither the sizes nor the preference for a change the user did not make", async () => {
    const split = { assistant: 28, "editor-area": 72 }
    setFrame({ sizes: { "workspace-split": split } })
    renderFrame()
    await screen.findByTestId("chat-pane")
    const library = { isUserInteraction: false }

    act(() => onLayoutChanged?.({ assistant: 0, "editor-area": 100 }, library))
    act(() => onLayoutChanged?.({ assistant: 37, "editor-area": 63 }, library))
    expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
    expect(useLayoutStore.getState().frame.sizes["workspace-split"]).toEqual(split)

    setFrame({ chatHidden: true })
    act(() => onLayoutChanged?.({ assistant: 30, "editor-area": 70 }))
    expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
    expect(useLayoutStore.getState().frame.sizes["workspace-split"]).toEqual({
      assistant: 30,
      "editor-area": 70,
    })
  })

  describe("a drag on a narrow window", () => {
    const width = window.innerWidth
    afterEach(() => {
      window.innerWidth = width
    })
    const stored = () =>
      useLayoutStore.getState().frame.sizes["workspace-split"] as {
        assistant: number
      }

    it("lowers the share that would close the chat being dragged", async () => {
      window.innerWidth = 900
      openTab()
      renderFrame()
      await screen.findByTestId("chat-pane")

      act(() => onLayoutChanged?.({ assistant: 45, "editor-area": 55 }))

      // 816px beside the rail and gaps, of which the content takes 480.
      expect(stored().assistant).toBeCloseTo((336 / 816) * 100, 3)
      expect(groupApi.setLayout).toHaveBeenLastCalledWith(stored())
      expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
      expect(screen.queryByRole("button", { name: "Show chat" })).toBeNull()
    })

    it("floats a hidden chat dragged open where it does not fit, keeping the old share", async () => {
      window.innerWidth = 800
      const split = { assistant: 28, "editor-area": 72 }
      setFrame({ chatHidden: true, sizes: { "workspace-split": split } })
      openTab()
      renderFrame()
      await screen.findByTestId("chat-pane")
      panelApi.collapse.mockClear()
      collapsed = false

      act(() => onLayoutChanged?.({ assistant: 40, "editor-area": 60 }))

      expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
      expect(useLayoutStore.getState().floating.chat).toBe(true)
      expect(stored()).toEqual(split)
      expect(panelApi.collapse).toHaveBeenCalled()
      expect(screen.getByRole("button", { name: "Hide chat" })).toBeInTheDocument()
    })
  })

  it("a layout change to assistant 0 sets chatHidden and keeps the saved split", async () => {
    const split = { assistant: 28, "editor-area": 72 }
    setFrame({ sizes: { "workspace-split": split } })
    renderFrame()
    await screen.findByTestId("chat-pane")

    act(() => onLayoutChanged?.({ assistant: 0, "editor-area": 100 }))

    expect(useLayoutStore.getState().frame.chatHidden).toBe(true)
    expect(useLayoutStore.getState().frame.sizes["workspace-split"]).toEqual(split)

    act(() => onLayoutChanged?.({ assistant: 30, "editor-area": 70 }))
    expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
  })

  it("collapses the column from the store and restores the saved split when cleared", async () => {
    const split = { assistant: 33, "editor-area": 67 }
    setFrame({ sizes: { "workspace-split": split } })
    renderFrame()
    await screen.findByTestId("chat-pane")

    act(() => useLayoutStore.getState().setChatHidden(true))
    expect(panelApi.collapse).toHaveBeenCalledTimes(1)
    // Collapsing leaves the Activity visible, so the live stream keeps running behind the pill.
    expect(chat()).toBeVisible()

    act(() => useLayoutStore.getState().setChatHidden(false))
    expect(groupApi.setLayout).toHaveBeenCalledWith(split)
  })

  // A 0px column must leave the tab order and the accessibility tree.
  it("makes the collapsed column inert", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    expect(screen.getByTestId("assistant")).not.toHaveAttribute("inert")

    act(() => useLayoutStore.getState().setChatHidden(true))
    expect(screen.getByTestId("assistant")).toHaveAttribute("inert")

    act(() => useLayoutStore.getState().setChatHidden(false))
    expect(screen.getByTestId("assistant")).not.toHaveAttribute("inert")
  })

  it("starts collapsed when chatHidden is persisted", async () => {
    setFrame({ chatHidden: true })
    renderFrame()
    await screen.findByTestId("chat-pane")

    expect(JSON.parse(screen.getByTestId("panel-group").dataset.defaultLayout ?? "null")).toEqual({
      assistant: 0,
      "editor-area": 100,
    })
  })

  it("gives the column its gap and edge back while a drag opens it, before the release", async () => {
    setFrame({ chatHidden: true })
    renderFrame()
    await screen.findByTestId("chat-pane")
    expect(screen.getByTestId("panel-group")).toHaveClass("-ml-(--stage-gap)")
    expect(screen.getByTestId("assistant")).toHaveClass("overflow-hidden!")

    act(() => onLayoutChange?.({ assistant: 30, "editor-area": 70 }))
    expect(useLayoutStore.getState().frame.chatHidden).toBe(true)
    expect(screen.getByTestId("panel-group")).not.toHaveClass("-ml-(--stage-gap)")
    expect(screen.getByTestId("assistant")).toHaveClass("overflow-card!")
  })

  it("labels the handle Show chat while hidden and Resize chat while showing", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    expect(screen.getByTestId("resize-handle")).toHaveAttribute("aria-label", "Resize chat")

    act(() => useLayoutStore.getState().setChatHidden(true))
    expect(screen.getByTestId("resize-handle")).toHaveAttribute("aria-label", "Show chat")
    // --border is nearly the ground, so the grip uses the stronger --input hairline.
    const grip = screen.getByTestId("chat-grip")
    expect(grip).toHaveClass("h-12", "w-1.5", "rounded-sm", "bg-input")
    expect(grip).not.toHaveClass("bg-border")
  })

  it("shows no grip while the chat shows", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    expect(screen.queryByTestId("chat-grip")).not.toBeInTheDocument()
  })

  it("ignores chatHidden in chat-only mode", async () => {
    setFrame({ chatHidden: true })
    renderApp(
      <WorkspaceFrame assistant={<ChatStub />} chatOnly>
        <Stage empty={HOME} />
      </WorkspaceFrame>,
      { route: "/projects/A", stub: fetchStub },
    )
    await screen.findByTestId("chat-pane")

    expect(panelApi.collapse).not.toHaveBeenCalled()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
    expect(screen.queryByTestId("editor-area")).not.toBeInTheDocument()
    expect(screen.getByTestId("assistant")).toHaveAttribute("data-default-size", "100%")
  })

  it("keeps the column mounted across the breakpoint flipping to mobile and back", async () => {
    renderFrame()
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")
    const box = draftBox()
    await userEvent.type(box, "half-typed")

    setMobile(true)
    expect(chat()).not.toBeVisible()
    expect(draftBox()).toBe(box)

    setMobile(false)
    expect(chat()).toBeVisible()
    expect(draftBox()).toBe(box)
    expect(box).toHaveValue("half-typed")
  })
})

describe("ChatToggle", () => {
  it("renders nothing on desktop", async () => {
    renderFrame({ toggle: true })
    await screen.findByTestId("chat-pane")

    expect(screen.queryByRole("button", { name: /show (assistant|stage)/i })).toBeNull()
  })

  it("renders on mobile even when the assistant is not configured yet", async () => {
    mobileFlag.set(true)
    renderFrame({ toggle: true, agent: "unconfigured" })
    await screen.findByTestId("chat-pane")

    expect(await screen.findByRole("button", { name: "Show assistant" })).toBeInTheDocument()
  })
})

describe("on mobile", () => {
  beforeEach(() => {
    mobileFlag.set(true)
  })

  /** The selected tab's index in the strip, the identity the swap must preserve. */
  const selectedTabIndex = () =>
    within(editorTabStrip())
      .getAllByRole("tab")
      .findIndex((t) => t.getAttribute("aria-selected") === "true")

  it("shows the stage first, with no handle", async () => {
    renderFrame({ toggle: true })
    await screen.findByTestId("chat-pane")

    expect(chat()).not.toBeVisible()
    expect(screen.getByTestId("home")).toBeVisible()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("swaps stage and assistant both ways, keeping the active tab and the draft", async () => {
    renderFrame({ toggle: true })
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    act(() => openSecondTab())
    expect(await within(editorTabStrip()).findAllByRole("tab")).toHaveLength(2)
    const selectedBefore = selectedTabIndex()
    const box = draftBox()
    await userEvent.type(box, "half-typed")

    const toggle = screen.getByRole("button", { name: "Show assistant" })
    expect(toggle).toHaveAttribute("aria-pressed", "false")
    await userEvent.click(toggle)

    expect(chat()).toBeVisible()
    expect(screen.queryByRole("tab")).not.toBeInTheDocument()

    const pressed = screen.getByRole("button", { name: "Show stage" })
    expect(pressed).toHaveAttribute("aria-pressed", "true")
    await userEvent.click(pressed)

    expect(chat()).not.toBeVisible()
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(2)
    expect(selectedTabIndex()).toBe(selectedBefore)
    expect(draftBox()).toBe(box)
    expect(box).toHaveValue("half-typed")
  })

  it("brings the stage forward when a tab opens while the assistant is showing", async () => {
    renderFrame({ toggle: true })
    await screen.findByTestId("chat-pane")
    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")
    await userEvent.click(screen.getByRole("button", { name: "Show assistant" }))
    expect(chat()).toBeVisible()

    act(() => openSecondTab())

    expect(chat()).not.toBeVisible()
    expect(within(editorTabStrip()).getAllByRole("tab")).toHaveLength(2)
  })
})

const ALPHA = {
  ...PROJECT,
  id: "A",
  name: "Alpha",
  effective_role: "owner" as const,
}

/** The real shell on a project route, with the column stubbed. */
const renderShell = (path = "/projects/A") =>
  renderApp(
    <>
      <ShortcutHost />
      <ChatToggle />
      <Routes>
        <Route
          path="projects/:projectId/*"
          element={<WorkspaceShell assistant={() => <ChatStub />} home={() => HOME} />}
        />
      </Routes>
    </>,
    { route: path, stub: fetchStub },
  )

describe("the workspace shell's chat-only mode", () => {
  it("renders no stage for an empty project and shows the column", async () => {
    routeProject(fetchStub, ALPHA)
    renderShell()

    await waitFor(() => expect(screen.queryByTestId("editor-area")).not.toBeInTheDocument())
    expect(screen.getByTestId("chat-pane")).toBeVisible()
    expect(screen.queryByTestId("home")).not.toBeInTheDocument()
    expect(screen.queryByTestId("resize-handle")).not.toBeInTheDocument()
  })

  it("brings in the stage when a tab opens and keeps the column's DOM node", async () => {
    routeProject(fetchStub, ALPHA)
    renderShell()
    await screen.findByTestId("chat-pane")
    const box = draftBox()
    await userEvent.type(box, "half-typed")

    act(() => openTab())
    await within(editorTabStrip()).findByRole("tab")

    expect(draftBox()).toBe(box)
    expect(box).toHaveValue("half-typed")
    expect(screen.getByTestId("editor-area")).toBeInTheDocument()
  })

  it("shows Home beside the column below md for a project with a network", async () => {
    mobileFlag.set(true)
    routeProject(fetchStub, ALPHA, { networks: [NETWORK_ENTRY] })
    renderShell()

    expect(await screen.findByTestId("home")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Show assistant" })).toBeInTheDocument()
    expect(screen.getByTestId("editor-area")).toBeInTheDocument()
  })

  it("shows the chat pane and no chat toggle on mobile for an empty project", async () => {
    mobileFlag.set(true)
    routeProject(fetchStub, ALPHA)
    renderShell()

    await waitFor(() => expect(screen.getByTestId("chat-pane")).toBeVisible())
    expect(screen.queryByRole("button", { name: /show (assistant|stage)/i })).toBeNull()
  })
})

describe("the inspector column", () => {
  const net = (path: string) => ({
    kind: "network" as const,
    path,
    projectId: "A",
  })
  const netRef = (path: string) => ({ kind: "network" as const, id: path })
  const mod = isMac ? { metaKey: true } : { ctrlKey: true }
  const column = () => screen.queryByTestId("inspector")
  const button = () => screen.queryByRole("button", { name: "Inspector" })
  const pressI = (target: Element | Window = window) =>
    fireEvent.keyDown(target, { key: "i", ...mod })

  const width = window.innerWidth
  let original: unknown
  beforeEach(() => {
    // Room for the column beside each of two groups.
    window.innerWidth = 2560
    const kind = rendererOf("network")!
    original = kind.inspector
    kind.inspector = [
      {
        id: "a",
        label: "Alpha section",
        component: ({ desc }) => <div>A for {(desc as unknown as { path: string }).path}</div>,
      },
      {
        id: "b",
        label: "Broken section",
        component: () => {
          throw new Error("boom")
        },
      },
    ]
  })
  afterEach(() => {
    rendererOf("network")!.inspector = original as never
    window.innerWidth = width
  })

  const renderOpen = async (...paths: string[]) => {
    renderShell()
    act(() => paths.forEach((p) => openTabDoor(net(p))))
    await screen.findByRole("button", { name: "Inspector" })
  }

  it("is hidden by default and the button opens and closes it", async () => {
    const user = userEvent.setup()
    await renderOpen("n1")
    expect(column()).toBeNull()
    await user.click(button()!)
    expect(await screen.findByText("A for n1")).toBeInTheDocument()
    expect(button()).toHaveAttribute("aria-pressed", "true")
    await user.click(button()!)
    expect(column()).toBeNull()
  })

  it("keeps the other sections and the content when one section fails", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    await renderOpen("n1")
    act(() => useLayoutStore.getState().setInspector(netRef("n1"), true))
    expect(await screen.findByText("A for n1")).toBeInTheDocument()
    expect(screen.getByText("Alpha section")).toBeInTheDocument()
    expect(screen.getByText("Broken section")).toBeInTheDocument()
  })

  it("toggles on Mod+I", async () => {
    await renderOpen("n1")
    pressI()
    expect(await screen.findByTestId("inspector")).toBeInTheDocument()
    pressI()
    await waitFor(() => expect(column()).toBeNull())
  })

  it("stands aside for Mod+I inside a contenteditable", async () => {
    await renderOpen("n1")
    const editable = document.createElement("div")
    editable.contentEditable = "true"
    document.body.append(editable)
    // jsdom does not reflect contentEditable, so state the property the handler reads.
    Object.defineProperty(editable, "isContentEditable", { value: true })
    pressI(editable)
    expect(column()).toBeNull()
    editable.remove()
  })

  it("remembers the state per tab", async () => {
    await renderOpen("n1", "n2")
    const user = userEvent.setup()
    await user.click(button()!)
    await screen.findByText("A for n2")
    act(() => useLayoutStore.getState().activate(netRef("n1")))
    await waitFor(() => expect(column()).toBeNull())
    act(() => useLayoutStore.getState().activate(netRef("n2")))
    expect(await screen.findByText("A for n2")).toBeInTheDocument()
  })

  it("follows a tab moved into another group", async () => {
    await renderOpen("n1", "n2")
    act(() => useLayoutStore.getState().setInspector(netRef("n2"), true))
    await screen.findByText("A for n2")
    act(() => useLayoutStore.getState().newGroup(netRef("n2"), "right", null, net("n2")))
    expect(await screen.findByText("A for n2")).toBeInTheDocument()
  })

  it("shows a column only in the focused group", async () => {
    await renderOpen("n1", "n2")
    act(() => {
      const s = useLayoutStore.getState()
      s.setInspector(netRef("n1"), true)
      s.setInspector(netRef("n2"), true)
      s.newGroup(netRef("n2"), "right", null, net("n2"))
    })
    await screen.findByText("A for n2")
    expect(screen.queryByText("A for n1")).toBeNull()
    const first = document.querySelector("[data-group-id]")!
    act(() => {
      const s = useLayoutStore.getState()
      s.focusGroup(first.getAttribute("data-group-id")!)
    })
    expect(await screen.findByText("A for n1")).toBeInTheDocument()
    expect(screen.queryByText("A for n2")).toBeNull()
  })

  it("shows a remembered column when the button is clicked in an unfocused group", async () => {
    await renderOpen("n1", "n2")
    act(() => {
      const s = useLayoutStore.getState()
      s.setInspector(netRef("n1"), true)
      s.newGroup(netRef("n2"), "right", null, net("n2"))
    })
    await waitFor(() =>
      expect(screen.getAllByRole("button", { name: "Inspector" })).toHaveLength(2),
    )
    expect(column()).toBeNull()
    const first = document.querySelector("[data-group-id]")!
    await userEvent.click(within(first as HTMLElement).getByRole("button", { name: "Inspector" }))
    expect(await screen.findByText("A for n1")).toBeInTheDocument()
    expect(inspectorOpen(useLayoutStore.getState(), netRef("n1"))).toBe(true)
  })

  it("shows no column beside the missing placeholder of a tab whose artifact is gone", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    fetchStub.route("/api/v1/projects/A/networks/detail", { detail: "gone" }, 404)
    rendererOf("network")!.inspector = [
      {
        id: "a",
        label: "Alpha section",
        component: function DetailSection({ desc }) {
          const { path, projectId } = desc as unknown as {
            path: string
            projectId: string
          }
          const { data } = useNetworkDetail(projectId, path)
          return <div>A for {data?.path}</div>
        },
      },
    ]
    renderShell()
    act(() => {
      openTabDoor(net("n1"))
      useLayoutStore.getState().setInspector(netRef("n1"), true)
    })
    expect(await screen.findByText("This network no longer exists")).toBeInTheDocument()
    expect(column()).toBeNull()
    expect(button()).toBeNull()
    expect(screen.queryByText("Page not found")).toBeNull()
  })

  it("shows no button or column on a tab another project owns", async () => {
    const kind = rendererOf("network")!
    const useOwner = kind.useOwner
    kind.useOwner = () => ({ projectId: "B" })
    try {
      renderShell()
      act(() => {
        openTabDoor(net("n1"))
        useLayoutStore.getState().setInspector(netRef("n1"), true)
      })
      expect(await screen.findByText("This network no longer exists")).toBeInTheDocument()
      expect(column()).toBeNull()
      expect(button()).toBeNull()
    } finally {
      kind.useOwner = useOwner
    }
  })

  it("shows no button and ignores Mod+I for a kind without sections", async () => {
    renderShell()
    act(() => openTabDoor({ kind: "home", projectId: "A" }))
    await screen.findByRole("tab", { name: /home/i })
    expect(button()).toBeNull()
    pressI()
    expect(column()).toBeNull()
    expect(useLayoutStore.getState().activeProjectId).toBe("A")
  })

  it("shows no button on mobile", async () => {
    await renderOpen("n1")
    await setMobile(true)
    expect(button()).toBeNull()
  })
})

describe("the chat and group shortcuts on the workspace shell", () => {
  const mod = isMac ? { metaKey: true } : { ctrlKey: true }
  const hidden = () => useLayoutStore.getState().frame.chatHidden
  const groups = () => activeSlice(useLayoutStore.getState())!.history.present.groups.length
  const net = (path: string) => ({
    kind: "network" as const,
    path,
    projectId: "A",
  })

  const renderOpen = async () => {
    routeProject(fetchStub, ALPHA, { networks: [NETWORK_ENTRY] })
    renderShell()
    act(() => openTabDoor(net("n1")))
    await within(editorTabStrip()).findByRole("tab")
  }

  it("Mod+J toggles the chat once per press, also from a text field", async () => {
    await renderOpen()
    const ev = new KeyboardEvent("keydown", {
      key: "j",
      ...mod,
      cancelable: true,
      bubbles: true,
    })
    act(() => void window.dispatchEvent(ev))
    expect(hidden()).toBe(true)
    expect(ev.defaultPrevented).toBe(true)
    fireEvent.keyDown(draftBox(), { key: "j", ...mod })
    expect(hidden()).toBe(false)
    fireEvent.keyDown(window, { key: "j", ...mod, repeat: true })
    expect(hidden()).toBe(false)
  })

  it("Mod+J does nothing below md", async () => {
    await renderOpen()
    await setMobile(true)
    fireEvent.keyDown(window, { key: "j", ...mod })
    expect(hidden()).toBe(false)
  })

  it("Mod+J does nothing in chat-only mode", async () => {
    routeProject(fetchStub, ALPHA)
    renderShell()
    await waitFor(() => expect(screen.queryByTestId("editor-area")).not.toBeInTheDocument())
    fireEvent.keyDown(window, { key: "j", ...mod })
    expect(hidden()).toBe(false)
  })

  it("Mod+\\ on a single tab opens the Explorer view and leaves the stage alone", async () => {
    await renderOpen()
    fireEvent.keyDown(window, { key: "\\", ...mod })
    expect(useShellStore.getState().views.A).toBe("explorer")
    expect(groups()).toBe(1)
  })

  it("Mod+\\ opens a new group outside text fields only, and not below md", async () => {
    await renderOpen()
    act(() => openTabDoor(net("n2")))
    fireEvent.keyDown(draftBox(), { key: "\\", ...mod })
    expect(groups()).toBe(1)
    await setMobile(true)
    fireEvent.keyDown(window, { key: "\\", ...mod })
    expect(groups()).toBe(1)
    await setMobile(false)
    fireEvent.keyDown(window, { key: "\\", ...mod })
    expect(groups()).toBe(2)
  })
})
