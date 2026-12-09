import { beforeEach, describe, expect, it } from "vitest"
import { useRenameStore } from "./rename"

beforeEach(() => useRenameStore.setState(useRenameStore.getInitialState()))

describe("inline rename state", () => {
  it("starts and stops, and is never persisted", () => {
    const s = () => useRenameStore.getState()
    expect(s().renaming).toBeNull()
    s().startRename({ kind: "map", key: "m1", where: "tab" })
    expect(s().renaming).toEqual({ kind: "map", key: "m1", where: "tab" })
    s().startRename({ kind: "map", key: "m2", where: "row" })
    expect(s().renaming).toEqual({ kind: "map", key: "m2", where: "row" })
    s().stopRename()
    expect(s().renaming).toBeNull()
    expect(Object.keys(localStorage)).toEqual([])
  })
})
