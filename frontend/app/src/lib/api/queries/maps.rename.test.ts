/** A closed-map rename sends the row's newer token over a stale detail cache. */
import { beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import type { MapResponse } from "@/lib/api/types"
import { MapConflictError, mapKeys, putMap, renameMapById } from "./maps"

const U1 = "2026-08-04T10:00:00"
const U2 = "2026-08-04T10:00:05"
const U3 = "2026-08-04T10:00:09"
const map = (updated_at: string, name = "Map"): MapResponse => ({
  id: "m1",
  name,
  project_id: "p1",
  spec: { version: 1, layers: [] },
  created_at: U1,
  updated_at,
})

let http: FetchStub
beforeEach(() => {
  http = stubFetch()
})

describe("renameMapById", () => {
  it("sends the row's newer token when the detail cache is older", async () => {
    // The server accepts only U2.
    http.route("/api/v1/maps/m1", (req: { body: unknown }) =>
      (req.body as { updated_at: string }).updated_at === U2
        ? map("2026-08-04T10:00:09", "Wind")
        : { detail: "changed", map: map(U2) },
    )
    const qc = testQueryClient()
    qc.setQueryData(mapKeys.detail("m1"), map(U1))

    await renameMapById(qc, "m1", "Wind", U2).catch(() => {})

    const put = http.requests.find((r) => r.method === "PUT")!
    expect((put.body as { updated_at: string }).updated_at).toBe(U2)
  })
})

describe("putMap conflict", () => {
  it("keeps a newer cached copy when a late 409 carries an older one", async () => {
    http.route("/api/v1/maps/m1", { detail: "changed", map: map(U2, "Old") }, 409)
    const qc = testQueryClient()
    qc.setQueryData(mapKeys.detail("m1"), map(U3, "Newest"))

    const err = await putMap(qc, "m1", { name: "X", updated_at: U1 }).catch((e) => e)

    expect(err).toBeInstanceOf(MapConflictError)
    expect((err as MapConflictError).current?.updated_at).toBe(U2)
    expect(qc.getQueryData<MapResponse>(mapKeys.detail("m1"))?.updated_at).toBe(U3)
  })

  it("caches a newer 409 copy over an older cached one", async () => {
    http.route("/api/v1/maps/m1", { detail: "changed", map: map(U3, "New") }, 409)
    const qc = testQueryClient()
    qc.setQueryData(mapKeys.detail("m1"), map(U1))

    await putMap(qc, "m1", { name: "X", updated_at: U1 }).catch(() => {})

    expect(qc.getQueryData<MapResponse>(mapKeys.detail("m1"))?.updated_at).toBe(U3)
  })
})
