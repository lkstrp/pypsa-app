/** A missing join file offers a repair that swaps the primary source. */
import { expect, it } from "vitest"
import { PROJECT, renderAppHook, stubFetch, testQueryClient } from "@/test/query-harness"
import type { LayerInstance } from "./layers/contract"
import type { LayerRowModel } from "./model"
import { useSourceActions } from "./source-actions"

it("offers no primary-source repair when only the joined file is missing", () => {
  const http = stubFetch()
  http.route("/api/v1/projects/p1", { ...PROJECT, id: "p1", effective_role: "editor" })
  http.route("/api/v1/maps/m1", {
    id: "m1",
    name: "Map",
    project_id: "p1",
    spec: { version: 1, layers: [] },
    created_at: "2026-08-04T10:00:00",
    updated_at: "2026-08-04T10:00:00",
  })
  const { result } = renderAppHook(() => useSourceActions("m1"), {
    stub: http,
    client: testQueryClient(),
  })
  const row = {
    id: "g1",
    status: "missing",
    stateText: "values.csv is missing",
    instance: {
      id: "g1",
      type: "geometry",
      source: { kind: "file", path: "regions.geojson" },
      params: { query: { join: { file: "values.csv", value: "v" } } },
    } as unknown as LayerInstance,
  } as unknown as LayerRowModel
  const actions = result.current(row, { kind: "missing", path: "values.csv" })
  expect(actions.onRepair).toBeUndefined()
})

it("offers Mark as seen for a changed source with a hash, not for an empty one", () => {
  const http = stubFetch()
  http.route("/api/v1/projects/p1", { ...PROJECT, id: "p1", effective_role: "editor" })
  http.route("/api/v1/maps/m1", {
    id: "m1",
    name: "Map",
    project_id: "p1",
    spec: { version: 1, layers: [] },
    created_at: "2026-08-04T10:00:00",
    updated_at: "2026-08-04T10:00:00",
  })
  const { result } = renderAppHook(() => useSourceActions("m1"), {
    stub: http,
    client: testQueryClient(),
  })
  const row = {
    id: "g1",
    status: "changed",
    instance: { source: { kind: "file", path: "a" } },
  } as unknown as LayerRowModel
  const ready = (hash: string) => ({ kind: "ready", hash, data: null }) as never
  expect(result.current(row, ready("h2")).onMarkSeen).toBeDefined()
  expect(result.current(row, ready("")).onMarkSeen).toBeUndefined()
})
