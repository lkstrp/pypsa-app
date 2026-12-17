import { waitFor } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { mapKeys } from "@/lib/api/queries/maps"
import { stubFetch, testQueryClient, toasts } from "@/test/query-harness"
import { resolveTab, tabHref } from "@/workspace/codec"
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
    expect(MAP_KIND.sections[0].fields.map((f) => [f.name, f.history])).toEqual([
      ["cam", "replace"],
      ["t", "replace"],
    ])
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
      projectId: "p",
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
    const copy = {
      id: "m2",
      name: "Plan (copy)",
      project_id: "p",
      spec: { version: 1 as const, layers: [] },
      created_at: "t",
      updated_at: "t",
    }
    http.route("/api/v1/maps/m1/duplicate", copy)
    const queryClient = testQueryClient()
    const seed = vi.spyOn(queryClient, "setQueryData")
    const ctx = {
      projectId: "p",
      canEdit: true,
      open: () => {},
      startRename: () => {},
      queryClient,
    }
    const map = { id: "m1", name: "Plan" } as never
    const duplicate = MAP_KIND.explorer.actions(map, ctx).find((a) => a.label === "Duplicate")
    duplicate?.onSelect()
    await waitFor(() => expect(toasts()).toEqual([{ kind: "success", message: "Map duplicated" }]))
    expect(seed).toHaveBeenCalledWith(mapKeys.detail("m2"), copy)
    expect(http.requests.map((r) => [r.method, r.path])).toEqual([
      ["POST", "/api/v1/maps/m1/duplicate"],
    ])
  })
})
