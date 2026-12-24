/** `useResolvedChart` reads the chart behind an address, once when the address pins a version. */
import { act, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { renderAppHook, stubFetch, testQueryClient } from "@/test/query-harness"
import { reportDoc, resolvedChart, versionInfo } from "@/test/fixtures/documents"
import type { DocumentResponse } from "@/lib/api/types"
import { useResolvedChart } from "./charts"
import { useSaveDocument } from "./documents"

const ADDRESS = "chart:4f0c2a1e-9b7d-4c3a-8e21-5a6b7c8d9e0f"
const PATH = "/api/v1/projects/p1/charts/by-address"

function setup(address: string) {
  const http = stubFetch()
  http.route(PATH, resolvedChart())
  const client = testQueryClient()
  const hook = renderAppHook(() => useResolvedChart("p1", address), { stub: http, client })
  const reads = () => http.requests.filter((r) => r.path === PATH)
  return { ...hook, client, reads }
}

describe("useResolvedChart", () => {
  it("does not refetch a pinned address", async () => {
    const { result, client, reads } = setup(`${ADDRESS}@3`)
    await waitFor(() => expect(result.current.data?.title).toBe("Installed capacity"))
    await client.invalidateQueries()
    expect(reads()).toHaveLength(1)
  })

  it("rereads the address when a chart is saved", async () => {
    const saved: DocumentResponse = {
      id: "c1",
      kind: "chart",
      address: "chart:c1",
      name: "Installed capacity",
      slug: null,
      listed: true,
      project_id: "p1",
      effective_role: "owner",
      created_at: "2026-08-04T10:00:00Z",
      updated_at: "2026-08-04T10:00:00Z",
      body: { definition: resolvedChart().definition, caption: null },
      version: versionInfo(2),
    }
    const http = stubFetch()
    http.route(PATH, resolvedChart())
    http.route("/api/v1/projects/p1/documents/c1", saved)
    const { result, stub } = renderAppHook(
      () => ({ chart: useResolvedChart("p1", ADDRESS), save: useSaveDocument() }),
      { stub: http },
    )
    const reads = () => stub.requests.filter((r) => r.path === PATH)
    await waitFor(() => expect(result.current.chart.data).toBeDefined())
    await act(() =>
      result.current.save.mutateAsync({
        projectId: "p1",
        id: "c1",
        body: { kind: "chart", version: 1, body: saved.body, autosave: false },
      }),
    )
    await waitFor(() => expect(reads()).toHaveLength(2))
  })

  it.each([
    { cites: "cites", markdown: `::chart{address="${ADDRESS}" id="d1"}`, count: 2 },
    { cites: "does not cite", markdown: "No chart here.", count: 1 },
  ])(
    "reads an unlisted pinned address $count time(s) when a saved report $cites it",
    async ({ markdown, count }) => {
      const report = reportDoc({ id: "r1", project_id: "p1", markdown, version: 2 })
      const http = stubFetch()
      http.route(PATH, resolvedChart({ listed: false }))
      http.route("/api/v1/projects/p1/documents/r1", report)
      const client = testQueryClient()
      const { result, stub } = renderAppHook(
        () => ({ chart: useResolvedChart("p1", `${ADDRESS}@3`), save: useSaveDocument() }),
        { stub: http, client },
      )
      await waitFor(() => expect(result.current.chart.data?.listed).toBe(false))
      http.route(PATH, resolvedChart({ listed: true }))
      await act(() =>
        result.current.save.mutateAsync({
          projectId: "p1",
          id: "r1",
          body: { kind: "report", version: 1, body: report.body, autosave: false },
        }),
      )
      await waitFor(() => expect(client.isFetching()).toBe(0))
      expect(stub.requests.filter((r) => r.path === PATH)).toHaveLength(count)
    },
  )

  it("refetches an address that follows the newest version", async () => {
    const { result, client, reads } = setup(ADDRESS)
    await waitFor(() => expect(result.current.data?.title).toBe("Installed capacity"))
    await client.invalidateQueries()
    expect(reads()).toHaveLength(2)
  })
})
