import { renderHook } from "@testing-library/react"
import { afterEach, describe, expect, it } from "vitest"
import { act } from "react"
import { useLayoutStore } from "@/workspace"
import { useGroupCap } from "./use-group-cap"

const before = window.innerWidth
const widen = (width: number) => {
  window.innerWidth = width
  window.dispatchEvent(new Event("resize"))
}

afterEach(() => {
  window.innerWidth = before
})

describe("useGroupCap", () => {
  it("follows the window width", () => {
    window.innerWidth = 1532
    renderHook(() => useGroupCap())
    expect(useLayoutStore.getState().frame.maxGroups).toBe(3)
    act(() => widen(1531))
    expect(useLayoutStore.getState().frame.maxGroups).toBe(2)
    act(() => widen(1043))
    expect(useLayoutStore.getState().frame.maxGroups).toBe(1)
  })
})
