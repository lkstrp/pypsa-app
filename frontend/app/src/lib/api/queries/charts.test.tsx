/** `useResolvedChart` reads the chart behind an address, once when the address pins a version. */
import { act, waitFor } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { NETWORK_ENTRY, renderAppHook, stubFetch, testQueryClient } from "@/test/query-harness"
import { reportDoc, resolvedChart, versionInfo } from "@/test/fixtures/documents"
import type { DocumentResponse } from "@/lib/api/types"
import { useChartRender, useResolvedChart } from "./charts"
import { useSaveDocument } from "./documents"
import { LIVE_POLL_MS, useProjectNetworks } from "./networks"
import { useTableRender } from "./tables"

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

type Render = { error: unknown; isSuccess: boolean }

describe("a render of a network being converted", () => {
  const converting = {
    code: "network_converting",
    state: "converting",
    path: "a.record",
    detail: "Network a.record is being prepared. Try again in a moment.",
  }

  it.each([
    {
      name: "chart",
      route: "/api/v1/charts/render",
      useRender: (): Render => useChartRender("p1", {} as never, { throwOnError: false }),
    },
    {
      name: "table",
      route: "/api/v1/tables/render",
      useRender: (): Render => useTableRender("p1", {} as never, { throwOnError: false }),
    },
    {
      name: "cited chart",
      route: PATH,
      useRender: (): Render => useResolvedChart("p1", ADDRESS),
    },
  ])("draws a $name once the listing has its network ready", async ({ route, useRender }) => {
    const http = stubFetch()
    const list = (state: "converting" | "ready") =>
      http.route("/api/v1/projects/p1/networks", {
        data: [{ ...NETWORK_ENTRY, path: "a.record", state }],
      })
    const renders = () => http.requests.filter((r) => r.path === route).length
    http.route(route, converting, 409)
    list("converting")
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { result } = renderAppHook(useRender, { stub: http })
    await waitFor(() => expect(result.current.error).toBeTruthy())
    await act(() => vi.advanceTimersByTimeAsync(5 * LIVE_POLL_MS))
    expect(renders()).toBe(1)

    http.route(route, { columns: [], rows: [] }, 200)
    list("ready")
    await act(() => vi.advanceTimersByTimeAsync(2 * LIVE_POLL_MS))
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    vi.useRealTimers()
  })

  it("refreshes the listing that still has the network as available", async () => {
    const http = stubFetch()
    const LIST = "/api/v1/projects/p1/networks"
    http.route(LIST, { data: [{ ...NETWORK_ENTRY, path: "a.record", state: "available" }] })
    http.route(
      "/api/v1/charts/render",
      () => {
        // The render asked for the conversion, so the listing has moved on by itself.
        http.route(LIST, { data: [{ ...NETWORK_ENTRY, path: "a.record", state: "converting" }] })
        return converting
      },
      409,
    )
    const { result } = renderAppHook(
      () => ({
        listing: useProjectNetworks("p1"),
        render: useChartRender("p1", {} as never, { throwOnError: false }),
      }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.listing.data?.data[0]?.state).toBe("converting"))
  })

  it("asks a render over the rate limit again", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", { detail: "Too many requests" }, 429)
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { result } = renderAppHook(
      () => useChartRender("p1", {} as never, { throwOnError: false }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.error).toBeTruthy())
    http.route("/api/v1/charts/render", {}, 200)
    await act(() => vi.advanceTimersByTimeAsync(30_000))
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    vi.useRealTimers()
  })
})
