import { beforeEach, describe, expect, it } from "vitest"
import { tabKey } from "./codec"
import { resetAttention, useAttention } from "./attention"
import { resetFocus, useItemFocus } from "./focus"
import { TabProvider } from "./TabProvider"
import { addressTab, reveal } from "./reveal"
import { refKey } from "./layout/model"
import { activeSlice, refOf, useLayoutStore } from "./layout/store"
import type { TabDescriptor } from "./kinds"
import { act, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"

const P = "p1"
const net = (path: string): TabDescriptor => ({
  kind: "network",
  path,
  projectId: P,
})
const s = () => useLayoutStore.getState()
const fieldsOf = (d: TabDescriptor) => activeSlice(s())?.viewState[refKey(refOf(d))]?.fields
const tabs = () =>
  activeSlice(s())!.history.present.groups.flatMap((g) => g.tabs.map((t) => refKey(t.ref)))
/** What the tab's section is asked to focus, read the way a board does. */
function wantedAt(d: TabDescriptor, section: string) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <TabProvider groupId="g" desc={d}>
      {children}
    </TabProvider>
  )
  return renderHook(() => useItemFocus(section), { wrapper })
}

beforeEach(() => {
  localStorage.clear()
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  s().setActiveProject(P)
  resetAttention()
  resetFocus()
})

describe("addressTab", () => {
  it("builds the tab with section and item fields", () => {
    const t = addressTab({ surface: "network:a.nc", section: "results", item: "f1" }, P)!
    expect(t.desc).toEqual(net("a.nc"))
    expect(t.fields).toEqual({ section: "results", item: "f1" })
    expect([t.section, t.item]).toEqual(["results", "f1"])
  })

  it("drops a section the kind does not declare, with its item", () => {
    const t = addressTab({ surface: "network:a.nc", section: "nope", item: "f1" }, P)!
    expect(t).toMatchObject({
      fields: {},
      section: undefined,
      item: undefined,
    })
  })

  it("does not patch a section field the kind lacks", () => {
    const t = addressTab({ surface: "inputs:r1", section: "inputs", item: "f1" }, P)!
    expect(t.fields).toEqual({ item: "f1" })
    expect(t.section).toBe("inputs")
  })

  it("opens a file address at its figure", () => {
    const t = addressTab({ surface: "file:data/a.csv", section: "figure", item: "file-bars" }, P)!
    expect(t.desc).toEqual({ kind: "file", path: "data/a.csv", projectId: P })
    expect(t.fields).toEqual({ item: "file-bars" })
    expect([t.section, t.item]).toEqual(["figure", "file-bars"])
  })

  it("puts a bare address on no fields", () => {
    expect(addressTab({ surface: "network:a.nc" }, P)!.fields).toEqual({})
  })

  it("sends an item without a section to the default section", () => {
    expect(addressTab({ surface: "network:a.nc", item: "f1" }, P)!.section).toBe("results")
  })

  it("is null for a surface that does not decode", () => {
    expect(addressTab({ surface: "bogus:x" }, P)).toBeNull()
    expect(addressTab({ surface: "nocolon" }, P)).toBeNull()
  })

  it("is null for an id its kind refuses", () => {
    expect(addressTab({ surface: "network:" }, P)).toBeNull()
    expect(addressTab({ surface: "run:a/b" }, P)).toBeNull()
    expect(reveal({ surface: "run:a/b" }, P)).toBe(false)
    expect(tabs()).toEqual([])
  })
})

describe("reveal", () => {
  it("is false for another project and opens nothing", () => {
    expect(reveal({ surface: "network:a.nc" }, "other")).toBe(false)
    expect(tabs()).toEqual([])
  })

  it("is false for a surface that does not decode", () => {
    expect(reveal({ surface: "bogus:x" }, P)).toBe(false)
  })

  it("opens the tab with section and item and requests one focus", () => {
    expect(reveal({ surface: "network:a.nc", section: "map", item: "f1" }, P)).toBe(true)
    expect(fieldsOf(net("a.nc"))).toEqual({ section: "map", item: "f1" })
    expect(wantedAt(net("a.nc"), "map").result.current.wanted).toBe("f1")
    expect(wantedAt(net("a.nc"), "results").result.current.wanted).toBeUndefined()
  })

  it("requests no focus without an item", () => {
    reveal({ surface: "network:a.nc", section: "map" }, P)
    expect(wantedAt(net("a.nc"), "map").result.current.wanted).toBeUndefined()
  })

  it("placed sets the fields on the open tab and requests the focus", () => {
    s().open(net("a.nc"), { fields: { section: "map" } })
    reveal({ surface: "network:a.nc", section: "tables", item: "t1" }, P, {
      placed: true,
    })
    expect(fieldsOf(net("a.nc"))).toEqual({ section: "tables", item: "t1" })
    expect(wantedAt(net("a.nc"), "tables").result.current.wanted).toBe("t1")
  })

  it("placed with a bare address changes no field", () => {
    s().open(net("a.nc"), { fields: { section: "map", item: "f1" } })
    reveal({ surface: "network:a.nc" }, P, { placed: true })
    expect(fieldsOf(net("a.nc"))).toEqual({ section: "map", item: "f1" })
  })

  it("background opens behind the shown tab with its section only and flags it", () => {
    s().open(net("shown"))
    reveal({ surface: "network:a.nc", section: "map", item: "f1" }, P, {
      background: true,
    })
    expect(fieldsOf(net("a.nc"))).toEqual({ section: "map" })
    expect(activeSlice(s())!.history.present.groups[0].tabs[0].ref).toEqual(refOf(net("shown")))
    expect(useAttention.getState().unseen[tabKey(net("a.nc"))]).toEqual(["map"])
    expect(wantedAt(net("a.nc"), "map").result.current.wanted).toBeUndefined()
  })

  it("background leaves an open tab's fields alone and flags the section", () => {
    s().open(net("a.nc"), { fields: { section: "tables", item: "t1" } })
    reveal({ surface: "network:a.nc", section: "map", item: "f1" }, P, {
      background: true,
    })
    expect(fieldsOf(net("a.nc"))).toEqual({ section: "tables", item: "t1" })
    expect(useAttention.getState().unseen[tabKey(net("a.nc"))]).toEqual(["map"])
  })
})

describe("useItemFocus", () => {
  it("does nothing outside a tab", () => {
    const { result } = renderHook(() => useItemFocus("results"))
    expect(result.current.wanted).toBeUndefined()
    expect(() => {
      result.current.consume()
      result.current.setItem("x")
    }).not.toThrow()
  })
})

describe("useItemFocus in a tab", () => {
  it("consume takes the request once and setItem writes the field", () => {
    reveal({ surface: "network:a.nc", section: "map", item: "f1" }, P)
    const { result } = wantedAt(net("a.nc"), "map")
    expect(result.current.wanted).toBe("f1")
    act(() => result.current.consume())
    expect(result.current.wanted).toBeUndefined()
    act(() => result.current.setItem("f2"))
    expect(fieldsOf(net("a.nc"))).toMatchObject({ item: "f2" })
    act(() => result.current.setItem(null))
    expect(fieldsOf(net("a.nc"))?.item).toBeUndefined()
  })
})
