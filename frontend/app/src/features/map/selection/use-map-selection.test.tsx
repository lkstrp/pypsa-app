/** The hook drives the reducer from picks, lasso, search, mode and Escape. */
import { act, renderHook } from "@testing-library/react"
import { useState } from "react"
import { describe, expect, it, vi } from "vitest"
import type { ScenePick } from "@/components/map"
import type { MapSelection, SelectionLayer } from "./selection"
import { useMapSelection } from "./use-map-selection"

const typed = (prefix: string): SelectionLayer["type"] => ({
  select: (_d, pick) => [`${prefix}:${pick.id}`],
  lasso: (_d, hits) => hits.map((h) => `${prefix}:${h.id}`),
  search: (_d, q) =>
    ["north", "south"]
      .filter((n) => n.includes(q.toLowerCase()))
      .map((n) => ({ id: `${prefix}:${n}`, label: n })),
})
const layers: SelectionLayer[] = [
  { id: "a", type: typed("a"), data: null },
  { id: "b", type: typed("b"), data: null },
]
const pt = (id: string, layer: string): ScenePick => ({
  kind: "point",
  id,
  layer,
})

function setup(initial: MapSelection = { active: null, keys: [] }) {
  return renderHook(() => {
    const [value, setValue] = useState(initial)
    return useMapSelection(layers, value, setValue)
  })
}

describe("useMapSelection", () => {
  it("a click on another layer makes it active and drops the old keys", () => {
    const { result } = setup({ active: "a", keys: ["a:x"] })
    act(() => result.current.onPick([pt("y", "b")], { shift: false }))
    expect(result.current.selection).toEqual({ active: "b", keys: ["b:y"] })
  })

  it("ignores picks while in lasso mode", () => {
    const { result } = setup({ active: "a", keys: [] })
    act(() => result.current.setMode("lasso"))
    act(() => result.current.onPick([pt("y", "b")], { shift: false }))
    expect(result.current.selection.keys).toEqual([])
  })

  it("lasso hits on non-active layers are ignored", () => {
    const { result } = setup({ active: "a", keys: [] })
    act(() => result.current.onLasso([pt("x", "a"), pt("y", "b")], { shift: false }))
    expect(result.current.selection).toEqual({ active: "a", keys: ["a:x"] })
  })

  it("search lists the active layer's hits only and picking one selects it", () => {
    const { result } = setup({ active: "b", keys: [] })
    act(() => result.current.search.onQuery("nor"))
    expect(result.current.search.hits).toEqual([{ id: "b:north", label: "north" }])
    act(() => result.current.search.onPick("b:north"))
    expect(result.current.selection).toEqual({
      active: "b",
      keys: ["b:north"],
    })
  })

  it("search is empty without an active layer", () => {
    const { result } = setup()
    act(() => result.current.search.onQuery("nor"))
    expect(result.current.search.hits).toEqual([])
  })

  it("Escape clears the selection and claims the key", () => {
    const { result } = setup({ active: "a", keys: ["a:x"] })
    const preventDefault = vi.fn()
    act(() =>
      result.current.onSurfaceKeyDown({
        key: "Escape",
        preventDefault,
      } as unknown as React.KeyboardEvent<HTMLDivElement>),
    )
    expect(result.current.selection).toEqual({ active: "a", keys: [] })
    expect(preventDefault).toHaveBeenCalled()
  })

  it("leaves an Escape alone when nothing is selected", () => {
    const { result } = setup({ active: "a", keys: [] })
    const preventDefault = vi.fn()
    act(() =>
      result.current.onSurfaceKeyDown({
        key: "Escape",
        preventDefault,
      } as unknown as React.KeyboardEvent<HTMLDivElement>),
    )
    expect(preventDefault).not.toHaveBeenCalled()
  })

  it("setActive switches the owner and drops keys", () => {
    const { result } = setup({ active: "a", keys: ["a:x"] })
    act(() => result.current.setActive("b"))
    expect(result.current.selection).toEqual({ active: "b", keys: [] })
  })

  it("adds a plain lasso's hits to the selection and removes a Shift-lasso's", () => {
    const onValue = vi.fn()
    const { result } = renderHook(() =>
      useMapSelection(layers, { active: "a", keys: ["a:A", "a:B"] }, onValue),
    )
    result.current.onLasso([pt("C", "a")], { shift: false })
    expect(onValue).toHaveBeenLastCalledWith({ active: "a", keys: ["a:A", "a:B", "a:C"] })
    result.current.onLasso([pt("A", "a")], { shift: true })
    expect(onValue).toHaveBeenLastCalledWith({ active: "a", keys: ["a:B"] })
  })
})
