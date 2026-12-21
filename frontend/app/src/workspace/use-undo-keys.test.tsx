import { fireEvent, render } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { setTurnUndoer, useLayoutStore } from "@/workspace"
import { seedTabs, stageKeys } from "./layout/test-support"
import { useUndoKeys } from "./use-undo-keys"

function Host() {
  useUndoKeys()
  return null
}

const mod = isMac ? { metaKey: true } : { ctrlKey: true }
const net = (path: string) => ({
  kind: "network" as const,
  path,
  projectId: "p1",
})
const turn = { sessionId: "s1", messageId: "m1" }
const undoer = vi.fn(async () => {})
const s = () => useLayoutStore.getState()
const undoKey = () => fireEvent.keyDown(window, { key: "z", ...mod })
const redoKey = () => fireEvent.keyDown(window, { key: "z", shiftKey: true, ...mod })

describe("useUndoKeys with agent turns", () => {
  beforeEach(() => {
    undoer.mockClear()
    setTurnUndoer(undoer)
    seedTabs([net("a")])
    render(<Host />)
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
    s().revertAssistantTurn("p1", turn.messageId, s().projects.p1.history.present)
    const before = s().projects.p1.history
    redoKey()
    expect(s().projects.p1.history).toBe(before)
  })
})
