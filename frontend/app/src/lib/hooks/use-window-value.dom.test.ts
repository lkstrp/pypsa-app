import { act, renderHook } from "@testing-library/react"
import { describe, expect, it, onTestFinished } from "vitest"

import { useWindowValue } from "./use-window-value"

describe("useWindowValue", () => {
  it("follows a resize, re-rendering only when the value changes", () => {
    const width = window.innerWidth
    onTestFinished(() => void (window.innerWidth = width))
    const resize = (to: number) =>
      act(() => {
        window.innerWidth = to
        window.dispatchEvent(new Event("resize"))
      })
    let renders = 0
    const { result } = renderHook(() => {
      renders += 1
      return useWindowValue(() => window.innerWidth >= 1000)
    })

    resize(1500)
    expect(renders).toBe(1)

    resize(900)
    expect(result.current).toBe(false)
  })
})
