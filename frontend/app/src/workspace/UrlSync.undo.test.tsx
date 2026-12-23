/** Undo and redo keys as UrlSync mounts them, with agent turns on the history. */
import { fireEvent } from "@testing-library/react"
import { Route, Routes } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { ShortcutHost } from "@/lib/shortcuts/dispatch"
import { renderApp, stubFetch } from "@/test/query-harness"
import { setTurnUndoer, useLayoutStore } from "@/workspace"
import { seedTabs, stageKeys } from "./layout/test-support"
import { UrlSync } from "./UrlSync"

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
