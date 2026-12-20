import { act, renderHook } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  setFocusedFields,
  useFocusedDescriptor,
  useDescriptor,
  useProjectId,
  useScratch,
  useSetFields,
  useTabField,
} from "@/workspace/hooks"
import { EXECUTION_SCRATCH } from "@/features/runs/scratch"
import { resolveTab, tabHref } from "@/workspace/codec"
import { refKey } from "@/workspace/layout/model"
import { parseStoredWorkspace } from "@/workspace/layout/persistence"
import { refOf, useLayoutStore } from "@/workspace/layout/store"
import { seedTabs, tabStateOf } from "@/workspace/layout/test-support"
import { TabProvider } from "@/workspace/TabProvider"
import type { TabEntry, TabState } from "@/workspace/types"

const NET: TabEntry = {
  key: "network:n1",
  desc: { kind: "network", path: "n1", projectId: "p1" },
  state: { fields: {}, scratch: {} },
}
const RUN: TabEntry = {
  key: "run:r1",
  desc: { kind: "run", runId: "r1", projectId: "p1" },
  state: { fields: {}, scratch: {} },
}

/** Both tabs on the stage, NET active, with `state` as NET's view state. */
const seed = (state: Partial<TabState> = {}, active: TabEntry = NET) => {
  seedTabs([NET.desc, RUN.desc], state)
  useLayoutStore.getState().activate(refOf(active.desc))
}

const stored = (entry: TabEntry) => tabStateOf(entry.desc)

function Live({ entry, children }: { entry: TabEntry; children: ReactNode }) {
  return (
    <TabProvider groupId="g1" desc={entry.desc}>
      {children}
    </TabProvider>
  )
}

const inTab = (entry: TabEntry) =>
  function Wrapper({ children }: { children: ReactNode }) {
    return <Live entry={entry}>{children}</Live>
  }

beforeEach(() => {
  useLayoutStore.setState(useLayoutStore.getInitialState())
  seed()
})

describe("useTabField", () => {
  it("returns the kind's table default for an absent field", () => {
    const { result } = renderHook(() => [useTabField("section")[0], useTabField("pie")[0]], {
      wrapper: inTab(NET),
    })
    expect(result.current).toEqual(["results", true])
  })

  it("writes the field and deletes the key again when set to the default", () => {
    const { result } = renderHook(() => useTabField("pie"), { wrapper: inTab(NET) })
    act(() => result.current[1](false))
    expect(result.current[0]).toBe(false)
    expect(stored(NET).fields).toEqual({ pie: "0" })
    act(() => result.current[1](true))
    expect(result.current[0]).toBe(true)
    expect(stored(NET).fields).toEqual({})
  })

  it("round-trips an enum field, eliding the default member", () => {
    const { result } = renderHook(() => useTabField("section"), { wrapper: inTab(NET) })
    act(() => result.current[1]("tables"))
    expect(result.current[0]).toBe("tables")
    expect(stored(NET).fields).toEqual({ section: "tables" })
    act(() => result.current[1]("results"))
    expect(stored(NET).fields).toEqual({})
  })

  it("yields the default for a stored value the codec rejects", () => {
    seed({ fields: { pie: "maybe" } as never })
    const { result } = renderHook(() => useTabField("pie")[0], { wrapper: inTab(NET) })
    expect(result.current).toBe(true)
  })

  it("keeps a structured value's identity across renders", () => {
    seed({ fields: { hidden: "Line%3A,Link%3AH2" } })
    const { result, rerender } = renderHook(() => useTabField("hidden")[0], {
      wrapper: inTab(NET),
    })
    const first = result.current
    expect(first).toEqual(["Line:", "Link:H2"])
    rerender()
    expect(result.current).toBe(first)
  })

  it("types the values of a resolved ?pie=0&section=tables location", () => {
    const resolved = resolveTab("/projects/p1/networks/n1", "pie=0&section=tables")!
    expect(resolved.fields).toEqual(expect.objectContaining({ pie: "0", section: "tables" }))
    seed({ fields: { pie: "0", section: "tables" } })
    const { result } = renderHook(() => [useTabField("pie")[0], useTabField("section")[0]], {
      wrapper: inTab(NET),
    })
    expect(result.current).toEqual([false, "tables"])
  })

  it("throws for a field the tab's kind does not declare", () => {
    const quiet = () => {}
    const spy = vi.spyOn(console, "error").mockImplementation(quiet)
    expect(() => renderHook(() => useTabField("pie"), { wrapper: inTab(RUN) })).toThrow(
      /declares no field "pie"/,
    )
    spy.mockRestore()
  })
})

describe("field urls", () => {
  it("omits defaults and drops a rejected value", () => {
    expect(tabHref(NET.desc, { pie: "1", section: "results" })).toBe("/projects/p1/networks/n1")
    expect(tabHref(NET.desc, { pie: "0", section: "tables" })).toBe(
      "/projects/p1/networks/n1?section=tables&pie=0",
    )
    expect(tabHref(NET.desc, { pie: "maybe" })).toBe("/projects/p1/networks/n1")
  })
})

describe("useScratch", () => {
  it("yields the section's initial value for an empty slot and merges typed patches", () => {
    const { result } = renderHook(() => useScratch("execution"), { wrapper: inTab(RUN) })
    expect(result.current[0]).toEqual(EXECUTION_SCRATCH.initial)
    act(() => result.current[1]({ dimCached: true }))
    expect(result.current[0]).toEqual({ ...EXECUTION_SCRATCH.initial, dimCached: true })
    expect(stored(RUN).scratch).toEqual({ execution: { dimCached: true } })
  })

  it("keeps slots apart", () => {
    const { result } = renderHook(
      () => ({ execution: useScratch("execution"), config: useScratch("config") }),
      { wrapper: inTab(RUN) },
    )
    act(() => result.current.execution[1]({ row: "x" }))
    expect(result.current.execution[0].row).toBe("x")
    expect(result.current.config[0]).toEqual({ lens: "deviations", compareId: "" })
  })

  it("lands two patches made in one event, through a stable setter", () => {
    const { result } = renderHook(() => useScratch("execution"), { wrapper: inTab(RUN) })
    const setter = result.current[1]
    act(() => {
      setter({ row: "a" })
      setter({ dimCached: true })
    })
    expect(result.current[0]).toEqual({ ...EXECUTION_SCRATCH.initial, row: "a", dimCached: true })
    expect(result.current[1]).toBe(setter)
  })

  it("hands an updater the current slot", () => {
    const { result } = renderHook(() => useScratch("execution"), { wrapper: inTab(RUN) })
    act(() => {
      result.current[1]({ row: "ab" })
      result.current[1]((cur) => ({ row: `${cur.row}c` }))
    })
    expect(result.current[0].row).toBe("abc")
  })

  it("lands two nested updater writes made in one act", () => {
    const { result } = renderHook(() => useScratch("tables"), { wrapper: inTab(NET) })
    act(() => {
      result.current[1]((cur) => ({ ...cur, k: { ...cur.k, offset: 1 } }))
      result.current[1]((cur) => ({ ...cur, k: { ...cur.k, search: "s" } }))
    })
    expect(result.current[0]).toEqual({ k: { offset: 1, search: "s" } })
    expect(stored(NET).scratch).toEqual({ tables: { k: { offset: 1, search: "s" } } })
  })

  it("falls back to initial for a stale persisted slot", () => {
    const blob = {
      projects: {
        p1: {
          layout: { root: null },
          viewState: {
            [refKey(refOf(RUN.desc))]: { scratch: { execution: { row: 3, dimCached: "no" } } },
          },
        },
      },
    }
    const parsed = parseStoredWorkspace(blob)
    expect(parsed.projects.p1.viewState[refKey(refOf(RUN.desc))].scratch).toEqual({})
    seed()
    const { result } = renderHook(() => useScratch("execution"), { wrapper: inTab(RUN) })
    expect(result.current[0]).toEqual(EXECUTION_SCRATCH.initial)
  })

  it("rejects a section that carries no scratch at the type level", () => {
    const useOverview = () => {
      // @ts-expect-error overview declares no scratch
      useScratch("overview")
    }
    expect(useOverview).toBeTypeOf("function")
  })
})

describe("useDescriptor", () => {
  it("narrows to the tab's kind", () => {
    const { result } = renderHook(() => useDescriptor("network"), { wrapper: inTab(NET) })
    expect(result.current.path).toBe("n1")
  })

  it("throws on a kind mismatch", () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {})
    expect(() => renderHook(() => useDescriptor("report"), { wrapper: inTab(NET) })).toThrow(
      /Expected a report/,
    )
    spy.mockRestore()
  })
})

describe("useProjectId", () => {
  it("reads the active project and is undefined with none", () => {
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
    const { result } = renderHook(() => useProjectId())
    expect(result.current).toBeUndefined()
    act(() => useLayoutStore.getState().setActiveProject("p1"))
    expect(result.current).toBe("p1")
  })
})

describe("useSetFields", () => {
  it("patches this tab inside a provider, not the focused one", () => {
    seed()
    const { result } = renderHook(() => useSetFields(), { wrapper: inTab(RUN) })
    act(() => result.current({ section: "execution" }))
    expect(stored(RUN).fields).toEqual({ section: "execution" })
    expect(stored(NET).fields).toEqual({})
  })

  it("falls back to the focused tab outside a provider", () => {
    const { result } = renderHook(() => useSetFields())
    act(() => result.current({ section: "tables" }))
    expect(stored(NET).fields).toEqual({ section: "tables" })
    act(() => setFocusedFields({ section: "results" }))
    expect(stored(NET).fields).toEqual({})
  })
})

describe("useFocusedDescriptor", () => {
  it("follows the active tab of the group last interacted with", () => {
    const { result } = renderHook(() => useFocusedDescriptor())
    expect(result.current).toEqual(NET.desc)
    act(() => useLayoutStore.getState().newGroup(refOf(RUN.desc), "right", null, RUN.desc))
    expect(result.current).toEqual(RUN.desc)
    act(() => useLayoutStore.getState().focusGroup("g1"))
    expect(result.current).toEqual(NET.desc)
    act(() => useLayoutStore.getState().activate(refOf(RUN.desc)))
    expect(result.current).toEqual(RUN.desc)
  })

  it("is undefined with an empty stage and keeps its identity across renders", () => {
    const { result, rerender } = renderHook(() => useFocusedDescriptor())
    const first = result.current
    rerender()
    expect(result.current).toBe(first)
    act(() => useLayoutStore.getState().closeOthers(refOf(NET.desc)))
    act(() => useLayoutStore.getState().close(refOf(NET.desc)))
    expect(result.current).toBeUndefined()
  })
})
