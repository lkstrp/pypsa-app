/** Version tokens compare as text, so microseconds count. */
import { beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import type { MapResponse } from "@/lib/api/types"
import { mapKeys, newerToken, renameMapById } from "./maps"

const A = "2026-08-04T10:00:00.000001"
const B = "2026-08-04T10:00:00.000002"
const map = (updated_at: string): MapResponse => ({
  id: "m1",
  name: "Map",
  project_id: "p1",
  spec: { version: 1, layers: [] },
  created_at: A,
  updated_at,
})

let http: FetchStub
beforeEach(() => {
  http = stubFetch()
})

describe("newerToken", () => {
  it("orders tokens that differ only in microseconds", () => {
    expect(newerToken(A, B)).toBe(B)
    expect(newerToken(B, A)).toBe(B)
  })

  it("orders a token without a fraction before one with", () => {
    expect(newerToken("2026-08-04T10:00:00", A)).toBe(A)
    expect(newerToken(A, "2026-08-04T10:00:00")).toBe(A)
  })

  it("takes the second when the first is missing", () => {
    expect(newerToken(undefined, A)).toBe(A)
  })
})

describe("putMap cache", () => {
  it("keeps a cached copy that is newer by microseconds", async () => {
    http.route("/api/v1/maps/m1", () => map(A))
    const qc = testQueryClient()
    qc.setQueryData(mapKeys.detail("m1"), map(B))
    await renameMapById(qc, "m1", "Wind", A)
    expect(qc.getQueryData<MapResponse>(mapKeys.detail("m1"))?.updated_at).toBe(B)
    const put = http.requests.find((r) => r.method === "PUT")!
    expect((put.body as { updated_at: string }).updated_at).toBe(B)
  })
})
