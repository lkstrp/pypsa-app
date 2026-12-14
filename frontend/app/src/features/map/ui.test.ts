import { act, renderHook } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { useMapUi, useMapUiStore } from "./ui"

beforeEach(() => useMapUiStore.setState(useMapUiStore.getInitialState()))

describe("useMapUi", () => {
  it("starts with the sheet closed, the legend open and no picker", () => {
    const { result } = renderHook(() => useMapUi("m1"))
    expect(result.current).toMatchObject({
      sheet: false,
      legend: true,
      picker: null,
    })
  })

  it("keeps state per map and shares it between hooks on the same map", () => {
    const a = renderHook(() => useMapUi("m1"))
    const b = renderHook(() => useMapUi("m1"))
    const other = renderHook(() => useMapUi("m2"))
    act(() => a.result.current.setSheet(true))
    expect(b.result.current.sheet).toBe(true)
    expect(other.result.current.sheet).toBe(false)
  })

  it("opens and closes the sheet and the picker", () => {
    const { result } = renderHook(() => useMapUi("m1"))
    act(() => result.current.setSheet(true))
    act(() => result.current.openPicker({ mode: "repair", layerId: "l1" }))
    expect(result.current.sheet).toBe(true)
    expect(result.current.picker).toEqual({ mode: "repair", layerId: "l1" })
    act(() => result.current.closePicker())
    expect(result.current.picker).toBeNull()
  })
})
