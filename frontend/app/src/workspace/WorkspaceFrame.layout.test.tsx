/**
 * The frame over the real panel group, unmocked: the group validates every
 * layout against the panels registered at that moment, which a mock never does.
 */
import { useState } from "react"
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest"
import { Route, Routes } from "react-router"
import { PROJECT, renderApp, routeProject, stubFetch } from "@/test/query-harness"
import { DEFAULT_FRAME } from "./layout/persistence"
import { activeSlice, useLayoutStore } from "./layout/store"
import { Stage } from "./stage/Stage"
import { ShortcutHost, useShortcut } from "@/lib/shortcuts/dispatch"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { toggleChatHidden } from "./actions"
import { WorkspaceFrame } from "./WorkspaceFrame"
import WorkspaceShell from "./WorkspaceShell"

const mobile = vi.hoisted(() => {
  let value = false
  const listeners = new Set<() => void>()
  return {
    get: () => value,
    set: (next: boolean) => {
      value = next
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
  return { useIsMobile: () => useSyncExternalStore(mobile.subscribe, mobile.get) }
})

function Harness({ startChatOnly = true }: { startChatOnly?: boolean }) {
  const [chatOnly, setChatOnly] = useState(startChatOnly)
  const isMobile = useIsMobile()
  useShortcut("chat.toggle", toggleChatHidden, !chatOnly && !isMobile)
  return (
    <>
      <ShortcutHost />
      <button onClick={() => setChatOnly(false)}>bring in the stage</button>
      <WorkspaceFrame assistant={<div data-testid="chat-pane" />} chatOnly={chatOnly}>
        <div data-testid="stage" />
      </WorkspaceFrame>
    </>
  )
}

// jsdom lays nothing out, and the group defers every layout until it measures a width.
beforeAll(() => {
  Object.defineProperty(HTMLElement.prototype, "offsetWidth", { configurable: true, value: 1000 })
})
afterAll(() => {
  mobile.set(false)
  Reflect.deleteProperty(HTMLElement.prototype, "offsetWidth")
})

describe("WorkspaceFrame over the real panel group", () => {
  it("leaving chat-only brings in the stage and keeps the column's DOM node", async () => {
    renderApp(<Harness />, { route: "/projects/A", stub: stubFetch() })
    const chat = await screen.findByTestId("chat-pane")
    const card = screen.getByRole("region", { name: "Chat" })
    expect(card).toContainElement(chat)
    expect(document.getElementById("editor-area")).toBeNull()
    expect(screen.queryByText(/could not be displayed/i)).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "bring in the stage" }))

    expect(await screen.findByTestId("stage")).toBeInTheDocument()
    expect(screen.queryByText(/could not be displayed/i)).not.toBeInTheDocument()
    expect(screen.getByTestId("chat-pane")).toBe(chat)
    expect(screen.getByRole("region", { name: "Chat" })).toBe(card)
  })

  it("keeps the column's DOM node while Mod+J hides it and restores it at the saved split", async () => {
    const split = { assistant: 30, "editor-area": 70 }
    useLayoutStore.setState({ frame: { ...DEFAULT_FRAME, sizes: { "workspace-split": split } } })
    renderApp(<Harness startChatOnly={false} />, { route: "/projects/A", stub: stubFetch() })
    const chat = await screen.findByTestId("chat-pane")
    const panel = document.getElementById("assistant") as HTMLElement
    const card = screen.getByRole("region", { name: "Chat" })
    await screen.findByTestId("stage")
    expect(Number(panel.style.flexGrow)).toBe(30)
    expect(screen.queryByTestId("chat-grip")).not.toBeInTheDocument()

    await userEvent.keyboard("{Meta>}j{/Meta}{Control>}j{/Control}")
    await waitFor(() => expect(useLayoutStore.getState().frame.chatHidden).toBe(true))
    // The real handle must render the grip passed as its children.
    const handle = await screen.findByRole("separator", { name: "Show chat" })
    expect(within(handle).getByTestId("chat-grip")).toBeInTheDocument()
    await waitFor(() => expect(Number(panel.style.flexGrow)).toBe(0))
    expect(screen.getByTestId("chat-pane")).toBe(chat)
    expect(document.getElementById("assistant")).toBe(panel)

    await userEvent.keyboard("{Meta>}j{/Meta}{Control>}j{/Control}")
    await waitFor(() => expect(useLayoutStore.getState().frame.chatHidden).toBe(false))
    await waitFor(() => expect(Number(panel.style.flexGrow)).toBe(30))
    expect(screen.getByTestId("chat-pane")).toBe(chat)
    expect(screen.getByRole("region", { name: "Chat" })).toBe(card)
  })

  it("leaving chat-only with the chat hidden shows the column at the saved split", async () => {
    const split = { assistant: 30, "editor-area": 70 }
    useLayoutStore.setState({
      frame: { ...DEFAULT_FRAME, chatHidden: true, sizes: { "workspace-split": split } },
    })
    renderApp(<Harness />, { route: "/projects/A", stub: stubFetch() })
    const chat = await screen.findByTestId("chat-pane")

    await userEvent.click(screen.getByRole("button", { name: "bring in the stage" }))

    expect(await screen.findByTestId("stage")).toBeInTheDocument()
    expect(screen.getByTestId("chat-pane")).toBe(chat)
    expect(screen.queryByText(/could not be displayed/i)).not.toBeInTheDocument()
    await waitFor(() =>
      expect(Number(document.getElementById("assistant")?.style.flexGrow)).toBe(30),
    )
    expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
  })

  it("crossing below md and back with the chat hidden keeps the frame up and the column collapsed", async () => {
    const split = { assistant: 30, "editor-area": 70 }
    useLayoutStore.setState({ frame: { ...DEFAULT_FRAME, sizes: { "workspace-split": split } } })
    renderApp(<Harness startChatOnly={false} />, { route: "/projects/A", stub: stubFetch() })
    await screen.findByTestId("stage")
    act(() => useLayoutStore.getState().setChatHidden(true))
    await waitFor(() =>
      expect(Number(document.getElementById("assistant")!.style.flexGrow)).toBe(0),
    )

    act(() => mobile.set(true))
    await waitFor(() => expect(document.getElementById("editor-area")).not.toBeNull())
    act(() => mobile.set(false))

    await waitFor(() =>
      expect(Number(document.getElementById("assistant")?.style.flexGrow)).toBe(0),
    )
    expect(screen.queryByText(/could not be displayed/i)).not.toBeInTheDocument()
    expect(useLayoutStore.getState().frame.chatHidden).toBe(true)
  })
})

describe("WorkspaceShell over the real panel group", () => {
  const SPLIT = { assistant: 30, "editor-area": 70 }
  const TAB = { kind: "nope", id: "a" }

  /** A persisted layout with one open tab, as a reload finds it. */
  function renderShell({ chatHidden = false } = {}) {
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    const store = useLayoutStore.getState()
    store.setActiveProject("A")
    store.applyLink({
      groups: [
        {
          id: "g1",
          size: 100,
          active: 0,
          tabs: [{ ref: TAB, pinned: false, byAssistant: false }],
        },
      ],
    })
    store.setActiveProject(null)
    useLayoutStore.setState({
      frame: { ...DEFAULT_FRAME, chatHidden, sizes: { "workspace-split": SPLIT } },
    })
    const stub = stubFetch()
    routeProject(stub, { ...PROJECT, id: "A", effective_role: "owner" })
    // The reopened network tab reads these.
    stub.route("/api/v1/projects/A/networks/detail", { detail: "gone" }, 404)
    stub.route("/api/v1/projects/A/boards/results", { detail: "gone" }, 404)
    renderApp(
      <>
        <ShortcutHost />
        <Routes>
          <Route
            path="/projects/:projectId"
            element={
              <WorkspaceShell assistant={() => <div data-testid="chat-pane" />} home={() => null} />
            }
          />
        </Routes>
      </>,
      { route: "/projects/A", stub },
    )
  }
  const flexGrow = () => Number(document.getElementById("assistant")?.style.flexGrow)
  const TAB_DESC = { kind: "network", path: "n1", projectId: "A" } as const
  const closeTab = () => act(() => useLayoutStore.getState().close(TAB))

  it("returns to the chat alone when the last tab closes", async () => {
    renderShell()
    const chat = await screen.findByTestId("chat-pane")
    await screen.findByRole("region", { name: "Tab group 1" })

    closeTab()

    await waitFor(() => expect(screen.queryByRole("region", { name: /Tab group/ })).toBeNull())
    await waitFor(() => expect(flexGrow()).toBe(100))
    expect(screen.getByTestId("chat-pane")).toBe(chat)
  })

  it("fills the frame with a hidden chat when the last tab closes, and reopens at the split", async () => {
    renderShell({ chatHidden: true })
    await screen.findByRole("region", { name: "Tab group 1" })
    await waitFor(() => expect(flexGrow()).toBe(0))

    closeTab()

    await waitFor(() => expect(flexGrow()).toBe(100))
    expect(document.getElementById("assistant")).not.toHaveAttribute("inert")

    act(() => useLayoutStore.getState().open(TAB_DESC))

    await waitFor(() => expect(flexGrow()).toBe(30))
    expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
  })

  it("keeps the chat hidden across a reload with a tab open", async () => {
    renderShell({ chatHidden: true })

    await screen.findByRole("region", { name: "Tab group 1" })

    await waitFor(() => expect(flexGrow()).toBe(0))
    expect(useLayoutStore.getState().frame.chatHidden).toBe(true)
  })

  it("undoes to the chat alone and redoes the tabs back", async () => {
    renderShell()
    await screen.findByRole("region", { name: "Tab group 1" })
    closeTab()
    act(() => useLayoutStore.getState().open(TAB_DESC))
    await screen.findByRole("region", { name: "Tab group 1" })

    await userEvent.keyboard("{Meta>}z{/Meta}{Control>}z{/Control}")
    await waitFor(() => expect(screen.queryByRole("region", { name: /Tab group/ })).toBeNull())
    expect(screen.getByRole("region", { name: "Chat" })).toBeInTheDocument()

    await userEvent.keyboard("{Meta>}{Shift>}z{/Shift}{/Meta}{Control>}{Shift>}z{/Shift}{/Control}")
    expect(await screen.findByRole("region", { name: "Tab group 1" })).toBeInTheDocument()
  })
})

describe("Stage over the real panel group", () => {
  it("lays two groups out at their stored sizes and a closed group's size goes to its neighbour", async () => {
    const store = useLayoutStore.getState()
    store.setActiveProject("A")
    store.applyLink({
      groups: [
        {
          id: "g1",
          size: 70,
          active: 0,
          tabs: [{ ref: { kind: "nope", id: "a" }, pinned: false, byAssistant: false }],
        },
        {
          id: "g2",
          size: 30,
          active: 0,
          tabs: [{ ref: { kind: "nope", id: "b" }, pinned: false, byAssistant: false }],
        },
      ],
    })
    renderApp(<Stage empty={null} />, { route: "/projects/A", stub: stubFetch() })
    await screen.findAllByRole("tab")
    const card = (id: string) => document.querySelector(`[data-group-id="${id}"]`)
    expect(card("g1")).not.toBeNull()
    expect(card("g2")).not.toBeNull()
    expect(document.getElementById("g1")?.style.flexGrow).toBe("70")
    expect(screen.queryByText(/could not be displayed/i)).not.toBeInTheDocument()

    act(() => useLayoutStore.getState().close({ kind: "nope", id: "b" }))
    await waitFor(() => expect(card("g2")).toBeNull())
    expect(card("g1")).not.toBeNull()
    // A lone group renders without a panel, so the hand-off shows in its stored size.
    expect(activeSlice(useLayoutStore.getState())?.history.present.groups[0]?.size).toBe(100)
  })
})
