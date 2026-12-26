/** The map sources and the layer render live under the project, the render body is the layer alone. */
import { waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { renderAppHook, stubFetch, testQueryClient } from "@/test/query-harness"
import { mapKeys, mapLayerQuery, useMapSources } from "./maps"

describe("map sources", () => {
  it("reads the project's sources", async () => {
    const http = stubFetch()
    const sources = { networks: [], run_files: [], project_files: [] }
    http.route("/api/v1/projects/p1/map-sources", sources)
    const { result, client } = renderAppHook(() => useMapSources("p1"), {
      stub: http,
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(client.getQueryData(mapKeys.sources("p1"))).toEqual(sources)
  })
})

describe("mapLayerQuery", () => {
  it("posts the layer alone to the project's render route", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/p1/map-layers/render", {
      state: "missing",
      path: "a.tif",
    })
    const layer = {
      type: "grid",
      source: { kind: "file", path: "a.tif" },
      params: {},
    } as never
    const client = testQueryClient()
    const render = await client.fetchQuery(mapLayerQuery("p1", layer))
    expect(render).toEqual({ state: "missing", path: "a.tif" })
    const body = http.requests[0]!.body as Record<string, unknown>
    expect(Object.keys(body)).toEqual(["layer"])
    expect(body.layer).toMatchObject({
      id: "render",
      visible: true,
      type: "grid",
    })
  })
})
