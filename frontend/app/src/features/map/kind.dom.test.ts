import { renderHook, waitFor } from "@testing-library/react"
import { createElement, type ReactNode } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { documentKeys } from "@/lib/api/queries"
import { mapDoc } from "@/test/fixtures/documents"
import { QueryClientProvider } from "@tanstack/react-query"
import { stubFetch, testQueryClient, toasts } from "@/test/query-harness"
import { resolveTab, tabHref } from "@/workspace/codec"
import { finishRename } from "@/workspace/rename"
import { useMapDocStore } from "./doc"
import { MAP_KIND } from "./kind"

describe("MAP_KIND", () => {
  const desc = { kind: "map", projectId: "p", mapId: "m1" } as const

  it("identifies a map descriptor", () => {
    expect(MAP_KIND.isDescriptor(desc)).toBe(true)
    expect(MAP_KIND.isDescriptor({ kind: "map", projectId: "p" })).toBe(false)
  })

  it("has no sidebar View", () => {
    expect("View" in MAP_KIND).toBe(false)
  })

  it("keys and encodes on the map id", () => {
    expect(MAP_KIND.key(desc)).toBe("m1")
    expect(MAP_KIND.encodeId(desc)).toBe("m1")
  })

  it("decodes a non-empty id and round-trips", () => {
    expect(MAP_KIND.decodeId("m1", "p")).toEqual(desc)
    expect(MAP_KIND.decodeId("", "p")).toBeNull()
    expect(MAP_KIND.decodeId(MAP_KIND.encodeId(desc), "p")).toEqual(desc)
  })

  it("round-trips /projects/p/maps/m1", () => {
    expect(tabHref(desc)).toBe("/projects/p/maps/m1")
    expect(resolveTab("/projects/p/maps/m1")?.desc).toEqual(desc)
  })

  it("has one Layers section carrying the camera and the clock", () => {
    expect(MAP_KIND.sections.map((s) => [s.id, s.label])).toEqual([["layers", "Layers"]])
    expect(MAP_KIND.sections[0].fields.map((f) => f.name)).toEqual(["cam", "t"])
  })

  it("labels its explorer Maps at order 3", () => {
    expect(MAP_KIND.explorer.label).toBe("Maps")
    expect(MAP_KIND.explorer.order).toBe(3)
    expect(MAP_KIND.explorer.rowOf({ id: "m1", name: "Plan" } as never, "p")).toMatchObject({
      desc,
      label: "Plan",
    })
  })

  it("offers row and category actions to editors only", () => {
    const ctx = {
      projectId: "p1",
      canEdit: true,
      open: () => {},
      startRename: () => {},
      queryClient: {} as never,
    }
    const map = { id: "m1", name: "Plan" } as never
    const { explorer } = MAP_KIND
    expect(explorer.actions(map, ctx).map((a) => a.label)).toEqual([
      "Rename",
      "Duplicate",
      "Delete",
    ])
    expect(explorer.categoryActions(ctx).map((a) => a.label)).toEqual(["Create map"])
    const viewer = { ...ctx, canEdit: false }
    expect(explorer.actions(map, viewer)).toEqual([])
    expect(explorer.categoryActions(viewer)).toEqual([])
  })

  it("duplicates a map from its row action and caches the copy", async () => {
    const http = stubFetch()
    const copy = mapDoc({ id: "m2", name: "Plan (copy)" })
    http.route("/api/v1/projects/p1/documents/m1/duplicate", copy)
    const queryClient = testQueryClient()
    const seed = vi.spyOn(queryClient, "setQueryData")
    const ctx = {
      projectId: "p1",
      canEdit: true,
      open: () => {},
      startRename: () => {},
      queryClient,
    }
    const map = { id: "m1", name: "Plan" } as never
    const duplicate = MAP_KIND.explorer.actions(map, ctx).find((a) => a.label === "Duplicate")
    duplicate?.onSelect()
    await waitFor(() => expect(toasts()).toEqual([{ kind: "success", message: "Map duplicated" }]))
    expect(seed).toHaveBeenCalledWith(documentKeys.detail("m2"), copy)
    expect(http.requests.map((r) => [r.method, r.path])).toEqual([
      ["POST", "/api/v1/projects/p1/documents/m1/duplicate"],
    ])
  })
})

const draft = (name: string) => ({
  projectId: "p1",
  name,
  spec: { version: 1 as const, layers: [] },
  nameDirty: true,
  token: 1,
  dirty: true,
  saving: false,
})

/** The map as the server names it. */
function wrapper() {
  const http = stubFetch()
  http.route("/api/v1/projects/p1/documents", () => [mapDoc({ name: "Server" })])
  http.route("/api/v1/projects/p1/documents/m1", mapDoc({ name: "Server" }))
  const client = testQueryClient()
  return ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children)
}

/** An open draft's name is the effective name in the tab title and the explorer rows. */
describe("draft names", () => {
  beforeEach(() => {
    useMapDocStore.setState(useMapDocStore.getInitialState())
  })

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
