/**
 * UrlSync without the shell: single-tab links that carry an item, the write that is still in
 * flight, and the undo and redo keys with agent turns on the history.
 */
import { act, fireEvent, renderHook, waitFor } from "@testing-library/react"
import { Suspense, use, useEffect, useState, type ReactNode } from "react"
import { Route, Routes, useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { ShortcutHost } from "@/lib/shortcuts/dispatch"
import { renderApp, stubFetch } from "@/test/query-harness"
import { setTurnUndoer } from "@/workspace"
import { resetFocus, useItemFocus } from "./focus"
import { refKey } from "./layout/model"
import { activeSlice, refOf, useLayoutStore } from "./layout/store"
import { seedTabs, stageKeys } from "./layout/test-support"
import { TabProvider } from "./TabProvider"
import type { TabDescriptor } from "./kinds"
import { UrlSync } from "./UrlSync"

const NET: TabDescriptor = { kind: "network", path: "a.nc", projectId: "p1" }

function wanted(desc: TabDescriptor, section: string) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <TabProvider groupId="g" desc={desc}>
      {children}
    </TabProvider>
  )
  return renderHook(() => useItemFocus(section), { wrapper }).result.current.wanted
}

const open = (route: string) => {
  renderApp(
    <Routes>
      <Route path="/projects/:projectId/*" element={<UrlSync />} />
    </Routes>,
    { route, stub: stubFetch() },
  )
  useLayoutStore.getState().setActiveProject("p1")
}

describe("UrlSync item links", () => {
  beforeEach(() => {
    useLayoutStore.setState(useLayoutStore.getInitialState(), true)
    resetFocus()
  })

  it("opens the tab with section and item and requests one focus", () => {
    open("/projects/p1/networks/a.nc?section=map&item=f1")
    const fields = activeSlice(useLayoutStore.getState())?.viewState[refKey(refOf(NET))]?.fields
    expect(fields).toEqual({ section: "map", item: "f1" })
    expect(wanted(NET, "map")).toBe("f1")
  })

  it("uses the default section when the link names none", () => {
    open("/projects/p1/networks/a.nc?item=f1")
    expect(wanted(NET, "results")).toBe("f1")
  })

  it("lets a malformed item fall away", () => {
    open("/projects/p1/networks/a.nc?section=map&item=a%20b")
    const fields = activeSlice(useLayoutStore.getState())?.viewState[refKey(refOf(NET))]?.fields
    expect(fields).toEqual({ section: "map" })
    expect(wanted(NET, "map")).toBeUndefined()
  })

  it("requests nothing when the default section is unknown", () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    open("/projects/p1/runs/r1?item=f1")
    expect(wanted(run, "overview")).toBeUndefined()
    expect(wanted(run, "execution")).toBeUndefined()
  })
})

/**
 * The router commits a navigation in a transition, so a layout change that renders before the
 * commit sees the old location and must not write the same address again.
 */
it("does not repeat a write while the router has not committed it yet", async () => {
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  let release!: () => void
  const pending = new Promise<void>((r) => (release = r))
  // Suspends once the layout hash is the target, holding the router's transition open.
  function Hold() {
    if (useLocation().hash) use(pending)
    return null
  }
  const host = { settle: () => {} }
  function Host() {
    const [settled, setSettled] = useState(0)
    useEffect(() => {
      host.settle = () => setSettled((n) => n + 1)
    }, [])
    return (
      <>
        <UrlSync settled={settled} />
        <Hold />
      </>
    )
  }
  const keys: string[] = []
  function Probe() {
    const { key } = useLocation()
    if (keys.at(-1) !== key) keys.push(key)
    return null
  }
  renderApp(
    <Suspense fallback={null}>
      <Probe />
      <Routes>
        <Route path="/projects/:projectId/*" element={<Host />} />
      </Routes>
    </Suspense>,
    { route: "/projects/A/networks/n1", stub: stubFetch() },
  )

  await act(async () => host.settle())
  // Same encoding, new object, rendered while the write above is pending.
  await act(async () => {
    useLayoutStore.setState((s) => {
      const slice = activeSlice(s)!
      const present = structuredClone(slice.history.present)
      return {
        projects: { ...s.projects, A: { ...slice, history: { ...slice.history, present } } },
      }
    })
  })
  await act(async () => release())
  await waitFor(() => expect(keys.length).toBeGreaterThan(1))
  await act(async () => {})

  // The entry, then the one write: a repeated replace would mint a third key.
  expect(keys).toHaveLength(2)
})

const mod = isMac ? { metaKey: true } : { ctrlKey: true }
const net = (path: string) => ({ kind: "network" as const, path, projectId: "p1" })
const turn = { sessionId: "s1", messageId: "m1" }
const undoer = vi.fn(async () => {})
const s = () => useLayoutStore.getState()
const undoKey = (target: Window | Element = window) =>
  fireEvent.keyDown(target, { key: "z", ...mod })
const redoKey = () => fireEvent.keyDown(window, { key: "z", shiftKey: true, ...mod })

describe("undo keys mounted by UrlSync", () => {
  beforeEach(() => {
    undoer.mockClear()
    setTurnUndoer(undoer)
    seedTabs([net("a")])
    renderApp(
      <>
        <ShortcutHost />
        <input data-testid="field" />
        <Routes>
          <Route path="/projects/:projectId/*" element={<UrlSync />} />
        </Routes>
      </>,
      { route: "/projects/p1", stub: stubFetch() },
    )
  })

  it("calls the turn undoer when a turn is on top", () => {
    s().applyAssistant("p1", s().projects.p1.history.present, turn)
    undoKey()
    expect(undoer).toHaveBeenCalledWith(turn)
  })

  it("undoes the user's own step when that is on top", () => {
    s().applyAssistant("p1", s().projects.p1.history.present, turn)
    s().open(net("b"))
    undoKey()
    expect(undoer).not.toHaveBeenCalled()
    expect(stageKeys("p1")).toEqual(["network:a"])
    undoKey()
    expect(undoer).toHaveBeenCalledWith(turn)
  })

  it("does nothing on redo after a turn is undone", () => {
    s().applyAssistant("p1", s().projects.p1.history.present, turn)
    undoKey()
    s().revertAssistantTurn("p1", turn.messageId, s().projects.p1.history.present, [])
    const before = s().projects.p1.history
    redoKey()
    expect(s().projects.p1.history).toBe(before)
  })

  it("leaves the key to a focused text field", () => {
    s().open(net("b"))
    const input = document.querySelector<HTMLInputElement>('[data-testid="field"]')!
    input.focus()
    undoKey(input)
    expect(stageKeys("p1")).toEqual(["network:a", "network:b"])
  })
})
