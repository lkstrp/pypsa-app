/** A single-tab link that carries an item requests one focus on it. */
import { renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { Route, Routes } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import { renderApp, stubFetch } from "@/test/query-harness"
import { resetFocus, useItemFocus } from "./focus"
import { refKey } from "./layout/model"
import { activeSlice, refOf, useLayoutStore } from "./layout/store"
import { TabProvider } from "./TabProvider"
import type { TabDescriptor } from "./kinds"
import { UrlSync } from "./UrlSync"

const net: TabDescriptor = { kind: "network", path: "a.nc", projectId: "p1" }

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

beforeEach(() => {
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  resetFocus()
})

describe("UrlSync item links", () => {
  it("opens the tab with section and item and requests one focus", () => {
    open("/projects/p1/networks/a.nc?section=map&item=f1")
    const fields = activeSlice(useLayoutStore.getState())?.viewState[refKey(refOf(net))]?.fields
    expect(fields).toEqual({ section: "map", item: "f1" })
    expect(wanted(net, "map")).toBe("f1")
  })

  it("uses the default section when the link names none", () => {
    open("/projects/p1/networks/a.nc?item=f1")
    expect(wanted(net, "results")).toBe("f1")
  })

  it("lets a malformed item fall away", () => {
    open("/projects/p1/networks/a.nc?section=map&item=a%20b")
    const fields = activeSlice(useLayoutStore.getState())?.viewState[refKey(refOf(net))]?.fields
    expect(fields).toEqual({ section: "map" })
    expect(wanted(net, "map")).toBeUndefined()
  })

  it("requests nothing when the default section is unknown", () => {
    const run: TabDescriptor = { kind: "run", runId: "r1", projectId: "p1" }
    open("/projects/p1/runs/r1?item=f1")
    expect(wanted(run, "overview")).toBeUndefined()
    expect(wanted(run, "execution")).toBeUndefined()
  })
})
