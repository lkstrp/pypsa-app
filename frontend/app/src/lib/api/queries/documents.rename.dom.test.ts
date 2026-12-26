/** A closed-map rename sends the newer of the row's version and the cached detail's. */
import { beforeEach, describe, expect, it } from "vitest"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { mapDoc } from "@/test/fixtures/documents"
import type { MapDocument } from "@/lib/api/types"
import { DocumentConflictError, documentKeys, renameMapById } from "./documents"

const URL_M1 = "/api/v1/projects/p1/documents/m1"

let http: FetchStub
beforeEach(() => {
  http = stubFetch()
})

const sent = () => http.requests.find((r) => r.method === "PUT")!.body as Record<string, unknown>

describe("renameMapById", () => {
  it("sends the name alone, with the row's newer version over an older cache", async () => {
    http.route(URL_M1, () => mapDoc({ name: "Wind", version: 2 }))
    const qc = testQueryClient()
    qc.setQueryData(documentKeys.detail("m1"), mapDoc({ version: 1 }))

    await renameMapById(qc, "p1", "m1", "Wind", 2)

    expect(sent()).toEqual({
      kind: "map",
      version: 2,
      name: "Wind",
      autosave: false,
    })
  })

  it("keeps a cached copy that is newer than the row", async () => {
    http.route(URL_M1, () => mapDoc({ name: "Wind", version: 4 }))
    const qc = testQueryClient()
    qc.setQueryData(documentKeys.detail("m1"), mapDoc({ version: 4 }))

    await renameMapById(qc, "p1", "m1", "Wind", 2)

    expect(sent().version).toBe(4)
    expect(qc.getQueryData<MapDocument>(documentKeys.detail("m1"))?.name).toBe("Wind")
  })

  it("throws the conflict and caches the newer copy it carries", async () => {
    http.route(URL_M1, { detail: "changed", document: mapDoc({ name: "New", version: 3 }) }, 409)
    const qc = testQueryClient()
    qc.setQueryData(documentKeys.detail("m1"), mapDoc({ version: 1 }))

    const err = await renameMapById(qc, "p1", "m1", "X", 1).catch((e) => e)

    expect(err).toBeInstanceOf(DocumentConflictError)
    expect(qc.getQueryData<MapDocument>(documentKeys.detail("m1"))?.version.number).toBe(3)
  })
})
