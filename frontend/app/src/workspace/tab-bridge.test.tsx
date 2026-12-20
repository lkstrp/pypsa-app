import { act, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it } from "vitest"
import { inspectorOpen, refOf, TabProvider, useLayoutStore, useTabBridge } from "@/workspace"
import type { TabDescriptor } from "./kinds"

const desc: TabDescriptor = { kind: "network", path: "a", projectId: "p1" }

const wrapper = ({ children }: { children: ReactNode }) => (
  <TabProvider groupId="g1" desc={desc}>
    {children}
  </TabProvider>
)

beforeEach(() => {
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  useLayoutStore.getState().setActiveProject("p1")
})

describe("useTabBridge", () => {
  it("holds a value per name, shared by the tab's subtree", () => {
    const { result } = renderHook(
      () => ({ a: useTabBridge<number>("n"), b: useTabBridge<number>("n"), c: useTabBridge("m") }),
      { wrapper },
    )
    expect(result.current.b[0]).toBeUndefined()
    act(() => result.current.a[1](3))
    expect(result.current.b[0]).toBe(3)
    expect(result.current.c[0]).toBeUndefined()
    act(() => result.current.a[1](undefined))
    expect(result.current.b[0]).toBeUndefined()
  })

  it("resets when the provider remounts and never reaches the store", () => {
    const first = renderHook(() => useTabBridge<number>("n"), { wrapper })
    act(() => first.result.current[1](1))
    expect(JSON.stringify(useLayoutStore.getState().projects)).not.toContain('"n"')
    first.unmount()
    const second = renderHook(() => useTabBridge<number>("n"), { wrapper })
    expect(second.result.current[0]).toBeUndefined()
  })

  it("reads the inspector flag from the store", () => {
    useLayoutStore.getState().open(desc)
    useLayoutStore.getState().setInspector(refOf(desc), true)
    expect(inspectorOpen(useLayoutStore.getState(), refOf(desc))).toBe(true)
  })
})
