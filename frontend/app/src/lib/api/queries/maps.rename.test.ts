/** A closed-map rename sends the row's newer token over a stale detail cache. */
import { beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import type { MapResponse } from "@/lib/api/types"
import { mapKeys, renameMapById } from "./maps"

const U1 = "2026-08-04T10:00:00"
const U2 = "2026-08-04T10:00:05"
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
