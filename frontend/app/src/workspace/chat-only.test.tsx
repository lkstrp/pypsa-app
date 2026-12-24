import { act, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import {
  EMPTY_CONTENTS,
  PROJECT,
  renderAppHook,
  routeProject,
  RUN,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { useChatOnlyState } from "./chat-only"
import { DEFAULT_FRAME } from "./layout/persistence"
import { useLayoutStore } from "./layout/store"

let stub: FetchStub

beforeEach(() => {
  stub = stubFetch()
  routeProject(stub, { ...PROJECT, id: "A", effective_role: "owner" })
  useLayoutStore.setState({ projects: {}, activeProjectId: null, frame: { ...DEFAULT_FRAME } })
  useLayoutStore.getState().setActiveProject("A")
})

const width = window.innerWidth
afterEach(() => {
  window.innerWidth = width
})

const NET = { kind: "network", path: "n1", projectId: "A" } as const

describe("useChatOnlyState", () => {
  it("is chat-only without a project", () => {
    const { result } = renderAppHook(() => useChatOnlyState(undefined), { stub })
    expect(result.current).toBe("chat-only")
  })
})

describe("useChatOnlyState on desktop", () => {
  it("is pending until the project is the active one, so a reload never passes through chat-only", () => {
    useLayoutStore.getState().setActiveProject(null)
    const { result } = renderAppHook(() => useChatOnlyState("A"), { stub })
    expect(result.current).toBe("pending")
  })

  it("follows the open tabs alone, whatever the project holds", () => {
    routeProject(
      stub,
      { ...PROJECT, id: "A", effective_role: "owner" },
      { contents: { ...EMPTY_CONTENTS, runs: [RUN] } },
    )
    const { result } = renderAppHook(() => useChatOnlyState("A"), { stub })
    expect(result.current).toBe("chat-only")

    act(() => useLayoutStore.getState().open(NET))
    expect(result.current).toBe("split")

    act(() => useLayoutStore.getState().close({ kind: "network", id: "n1" }))
    expect(result.current).toBe("chat-only")
  })
})

describe("useChatOnlyState below md", () => {
  beforeEach(() => {
    window.innerWidth = 500
  })

  it("stays split after the last tab closes", async () => {
    const { result } = renderAppHook(() => useChatOnlyState("A"), { stub })
    await waitFor(() => expect(result.current).toBe("chat-only"))

    act(() => useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: "A" }))
    await waitFor(() => expect(result.current).toBe("split"))
    act(() => useLayoutStore.getState().close({ kind: "network", id: "n1" }))

    expect(result.current).toBe("split")
  })

  it("forgets the opened tab once another project showed", async () => {
    routeProject(stub, { ...PROJECT, id: "B", effective_role: "owner" })
    const { result, rerender } = renderAppHook((id: string) => useChatOnlyState(id), {
      stub,
      initialProps: "A",
    })
    await waitFor(() => expect(result.current).toBe("chat-only"))
    act(() => useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: "A" }))
    await waitFor(() => expect(result.current).toBe("split"))
    act(() => useLayoutStore.getState().close({ kind: "network", id: "n1" }))

    act(() => useLayoutStore.getState().setActiveProject("B"))
    rerender("B")
    await waitFor(() => expect(result.current).toBe("chat-only"))
    act(() => useLayoutStore.getState().setActiveProject("A"))
    rerender("A")

    await waitFor(() => expect(result.current).toBe("chat-only"))
  })

  it("falls back to split when the networks read fails", async () => {
    stub.route("/api/v1/projects/A/networks", { detail: "boom" }, 500)
    const { result } = renderAppHook(() => useChatOnlyState("A"), { stub })

    await waitFor(() => expect(result.current).toBe("split"))
  })
})
