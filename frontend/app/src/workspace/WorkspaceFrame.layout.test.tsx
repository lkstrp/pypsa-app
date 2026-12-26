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
  return {
    useIsMobile: () => useSyncExternalStore(mobile.subscribe, mobile.get),
    isMobileViewport: () => mobile.get(),
  }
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
  Object.defineProperty(HTMLElement.prototype, "offsetWidth", {
    configurable: true,
    value: 1000,
  })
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
    useLayoutStore.setState({
      frame: { ...DEFAULT_FRAME, sizes: { "workspace-split": split } },
    })
    renderApp(<Harness startChatOnly={false} />, {
      route: "/projects/A",
      stub: stubFetch(),
    })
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

  // The library's hit area reaches past the handle, onto the panels beside it.
  it.each([
    ["the handle of a hidden chat", true, () => screen.getByRole("separator")],
    ["the handle", false, () => screen.getByRole("separator")],
    ["the panel edge beside the handle", false, () => screen.getByTestId("stage")],
  ])("a double-click on %s stores the default split", async (_, chatHidden, target) => {
    useLayoutStore.setState({
      frame: {
        ...DEFAULT_FRAME,
        chatHidden,
        sizes: { "workspace-split": { assistant: 40, "editor-area": 60 } },
      },
    })
    renderApp(<Harness startChatOnly={false} />, { route: "/projects/A", stub: stubFetch() })
    await screen.findByTestId("stage")
    const panel = document.getElementById("assistant") as HTMLElement
    await waitFor(() => expect(Number(panel.style.flexGrow)).toBe(chatHidden ? 0 : 40))

    await userEvent.dblClick(target())

    expect(Number(panel.style.flexGrow)).toBe(28)
    expect(panel).not.toHaveAttribute("inert")
    const { frame } = useLayoutStore.getState()
    expect(frame.chatHidden).toBe(false)
    expect(frame.sizes["workspace-split"]).toEqual({ assistant: 28, "editor-area": 72 })
  })

  it("leaving chat-only with the chat hidden shows the column at the saved split", async () => {
    const split = { assistant: 30, "editor-area": 70 }
    useLayoutStore.setState({
      frame: {
        ...DEFAULT_FRAME,
        chatHidden: true,
        sizes: { "workspace-split": split },
      },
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

  /** A tab on the stage, without which the window closes nothing. */
  const openOne = () => {
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    useLayoutStore.getState().setActiveProject("A")
    // A kind nothing renders, so the pane reads nothing.
    const ref = { kind: "nope", id: "a" }
    useLayoutStore.getState().applyLink({
      groups: [
        { id: "g1", size: 100, active: 0, tabs: [{ ref, pinned: false, byAssistant: false }] },
      ],
    })
  }
  const atWidth = async (width: number, run: () => Promise<void>) => {
    const before = window.innerWidth
    window.innerWidth = width
    try {
      await run()
    } finally {
      window.innerWidth = before
    }
  }
  const resize = (width: number) =>
    act(() => {
      window.innerWidth = width
      window.dispatchEvent(new Event("resize"))
    })
  const flexGrow = () => Number(document.getElementById("assistant")?.style.flexGrow)

  it("keeps the stored split while the window closes the chat, and restores it", async () => {
    const split = { assistant: 30, "editor-area": 70 }
    openOne()
    useLayoutStore.setState({
      frame: { ...DEFAULT_FRAME, sizes: { "workspace-split": split } },
    })
    await atWidth(1200, async () => {
      renderApp(<Harness startChatOnly={false} />, {
        route: "/projects/A",
        stub: stubFetch(),
      })
      await screen.findByTestId("stage")
      resize(800)
      await waitFor(() => expect(flexGrow()).toBe(0))
      resize(1200)
      await waitFor(() => expect(flexGrow()).toBe(30))
      expect(useLayoutStore.getState().frame.sizes["workspace-split"]).toEqual(split)
      expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
    })
  })

  /** Reports browser-like sizes of `group.width` and its panels' shares to the library's observers. */
  const fakeLayout = (width: number) => {
    const group = { width }
    const observers: { seen: Map<Element, number | null>; deliver: ResizeObserverCallback }[] = []
    class Observer {
      seen = new Map<Element, number | null>()
      deliver: ResizeObserverCallback
      constructor(deliver: ResizeObserverCallback) {
        this.deliver = deliver
        observers.push(this)
      }
      observe = (e: Element) => void this.seen.set(e, null)
      unobserve = (e: Element) => void this.seen.delete(e)
      disconnect = () => this.seen.clear()
    }
    const original = window.ResizeObserver
    window.ResizeObserver = Observer
    const offset = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetWidth")!
    Object.defineProperty(HTMLElement.prototype, "offsetWidth", {
      configurable: true,
      get(this: HTMLElement) {
        if (!this.hasAttribute("data-panel")) return group.width
        return (group.width * Number(this.style.flexGrow)) / 100
      },
    })
    const settle = () => {
      let changed = true
      while (changed) {
        changed = false
        act(() => {
          for (const { seen, deliver } of observers) {
            const entries = [...seen].flatMap(([target, last]) => {
              const now = (target as HTMLElement).offsetWidth
              if (now === last) return []
              seen.set(target, now)
              // The library skips a panel entry with no box.
              return [{ target, borderBoxSize: [{}] } as unknown as ResizeObserverEntry]
            })
            if (entries.length === 0) continue
            changed = true
            deliver(entries, null as unknown as ResizeObserver)
          }
        })
      }
    }
    return {
      /** The window reports its new width before the group is measured again. */
      to: (next: number) => {
        resize(next)
        group.width = next
        settle()
      },
      settle,
      restore: () => {
        window.ResizeObserver = original
        Object.defineProperty(HTMLElement.prototype, "offsetWidth", offset)
      },
    }
  }

  it.each([
    ["a jump", 1600, [800, 1600]],
    ["small steps", 1600, [800, 850, 870, 900, 1000, 1200, 1600]],
    ["a narrow first load", 800, [1600]],
  ])("gives a chat the window closed its stored share after %s", async (_, start, widths) => {
    const split = { assistant: 30, "editor-area": 70 }
    openOne()
    useLayoutStore.setState({ frame: { ...DEFAULT_FRAME, sizes: { "workspace-split": split } } })
    const layout = fakeLayout(start)
    try {
      await atWidth(start, async () => {
        renderApp(<Harness startChatOnly={false} />, { route: "/projects/A", stub: stubFetch() })
        await screen.findByTestId("stage")
        layout.settle()
        for (const width of widths) layout.to(width)
        expect(flexGrow()).toBe(30)
        expect(useLayoutStore.getState().frame.sizes["workspace-split"]).toEqual(split)
        expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
      })
    } finally {
      layout.restore()
    }
  })

  it.each([
    ["narrowing", 2560, [1200], 25],
    ["a narrow first load", 1200, [], 25],
    ["a widening that reopens it", 800, [1600], 18.75],
  ])(
    "shows a stored share below the minimum at 300px after %s",
    async (_, start, widths, shown) => {
      // 300px on a 2560px window, under half of the minimum on a 1200px one.
      const split = { assistant: 11.8, "editor-area": 88.2 }
      openOne()
      useLayoutStore.setState({ frame: { ...DEFAULT_FRAME, sizes: { "workspace-split": split } } })
      const layout = fakeLayout(start)
      try {
        await atWidth(start, async () => {
          renderApp(<Harness startChatOnly={false} />, { route: "/projects/A", stub: stubFetch() })
          await screen.findByTestId("stage")
          layout.settle()
          for (const width of widths) layout.to(width)
          expect(flexGrow()).toBe(shown)
          act(() => toggleChatHidden())
          layout.settle()
          expect(flexGrow()).toBe(0)
          act(() => toggleChatHidden())
          layout.settle()
          expect(flexGrow()).toBe(shown)
          expect(useLayoutStore.getState().frame.sizes["workspace-split"]).toEqual(split)
        })
      } finally {
        layout.restore()
      }
    },
  )

  it("gives a chat Mod+J opened on a narrow window its stored share once widened", async () => {
    const split = { assistant: 28, "editor-area": 72 }
    openOne()
    useLayoutStore.setState({
      frame: { ...DEFAULT_FRAME, chatHidden: true, sizes: { "workspace-split": split } },
    })
    const layout = fakeLayout(1000)
    try {
      await atWidth(1000, async () => {
        renderApp(<Harness startChatOnly={false} />, { route: "/projects/A", stub: stubFetch() })
        await screen.findByTestId("stage")
        layout.settle()
        await userEvent.keyboard("{Meta>}j{/Meta}{Control>}j{/Control}")
        await waitFor(() => expect(flexGrow()).toBe(30))
        layout.settle()
        layout.to(1600)
        expect(flexGrow()).toBe(28)
        expect(useLayoutStore.getState().frame.sizes["workspace-split"]).toEqual(split)
      })
    } finally {
      layout.restore()
    }
  })

  it("leaves chat-only with the column closed on a narrow window", async () => {
    openOne()
    await atWidth(800, async () => {
      renderApp(<Harness />, { route: "/projects/A", stub: stubFetch() })
      await screen.findByTestId("chat-pane")
      await userEvent.click(screen.getByRole("button", { name: "bring in the stage" }))
      await screen.findByTestId("stage")
      await waitFor(() => expect(flexGrow()).toBe(0))
      expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
    })
  })

  it("crossing below md and back with the chat hidden keeps the frame up and the column collapsed", async () => {
    const split = { assistant: 30, "editor-area": 70 }
    useLayoutStore.setState({
      frame: { ...DEFAULT_FRAME, sizes: { "workspace-split": split } },
    })
    renderApp(<Harness startChatOnly={false} />, {
      route: "/projects/A",
      stub: stubFetch(),
    })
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
      frame: {
        ...DEFAULT_FRAME,
        chatHidden,
        sizes: { "workspace-split": SPLIT },
      },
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
          tabs: [
            {
              ref: { kind: "nope", id: "a" },
              pinned: false,
              byAssistant: false,
            },
          ],
        },
        {
          id: "g2",
          size: 30,
          active: 0,
          tabs: [
            {
              ref: { kind: "nope", id: "b" },
              pinned: false,
              byAssistant: false,
            },
          ],
        },
      ],
    })
    renderApp(<Stage empty={null} />, {
      route: "/projects/A",
      stub: stubFetch(),
    })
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
