/** An open draft's name is the effective name in the tab title and the explorer rows. */
import { renderHook, waitFor } from "@testing-library/react"
import { createElement, type ReactNode } from "react"
import { beforeEach, describe, expect, it } from "vitest"
import { QueryClientProvider } from "@tanstack/react-query"
import { mapDoc } from "@/test/fixtures/documents"
import { stubFetch, testQueryClient } from "@/test/query-harness"
import { finishRename } from "@/workspace/rename"
import { useMapDocStore } from "./doc"
import { MAP_KIND } from "./kind"

const draft = (name: string) => ({
  projectId: "p1",
  name,
  spec: { version: 1 as const, layers: [] },
  nameDirty: true,
  token: 1,
  dirty: true,
  saving: false,
})

beforeEach(() => {
  useMapDocStore.setState(useMapDocStore.getInitialState())
})

function wrapper() {
  const http = stubFetch()
  http.route("/api/v1/projects/p1/documents", () => [mapDoc({ name: "Server" })])
  http.route("/api/v1/projects/p1/documents/m1", mapDoc({ name: "Server" }))
  const client = testQueryClient()
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children)
}

describe("draft names", () => {
  it("useName prefers the draft name", () => {
    useMapDocStore.setState({ drafts: { m1: draft("Draft") } })
    const { result } = renderHook(
      () => MAP_KIND.useName({ kind: "map", projectId: "p1", mapId: "m1" }),
      {
        wrapper: wrapper(),
      },
    )
    expect(result.current).toBe("Draft")
  })

  it("explorer.useList overlays the draft name, so renaming to it is a no-op", async () => {
    useMapDocStore.setState({ drafts: { m1: draft("Draft") } })
    const { result } = renderHook(() => MAP_KIND.explorer.useList("p1"), {
      wrapper: wrapper(),
    })
    await waitFor(() => expect(result.current.items?.[0]?.name).toBe("Draft"))
    const row = MAP_KIND.explorer.rowOf(result.current.items![0]!, "p1")
    let applied = 0
    finishRename("Draft", row.label, () => applied++)
    expect(applied).toBe(0)
  })
})
