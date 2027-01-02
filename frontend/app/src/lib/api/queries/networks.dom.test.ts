/**
 * The project networks listing: polling while an entry converts, and the reads
 * of a record waiting for that listing and keying on its `version`. And the
 * upload's success toast.
 */
import { act, waitFor } from "@testing-library/react"
import { useLocation } from "react-router"
import { afterEach, describe, expect, it, vi } from "vitest"
import {
  NETWORK_ENTRY,
  apiRequests,
  recordInvalidations,
  renderAppHook,
  stubFetch,
  toasts,
} from "@/test/query-harness"
import { ApiError } from "@/lib/api/errors"
import {
  componentDataQuery,
  mapGeoQuery,
  mapSnapshotsQuery,
  networkKeys,
  networkMapSourcesQuery,
  useComponentData,
  useDeleteNetwork,
  useNetworkDetail,
  useProjectNetworks,
  useUploadNetwork,
} from "./networks"

const LIST = "/api/v1/projects/p1/networks"
const listing = (...data: (typeof NETWORK_ENTRY)[]) => ({ data })

afterEach(() => {
  vi.useRealTimers()
})

describe("useProjectNetworks", () => {
  it("polls every 2s while any entry is converting and stops once none is", async () => {
    const http = stubFetch()
    let call = 0
    http.route(LIST, () => {
      call += 1
      return listing(
        call < 3 ? { ...NETWORK_ENTRY, state: "converting", version: null } : NETWORK_ENTRY,
      )
    })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { result } = renderAppHook(() => useProjectNetworks("p1"), { stub: http })
    await waitFor(() => expect(result.current.data?.data[0].state).toBe("converting"))
    expect(call).toBe(1)
    await act(() => vi.advanceTimersByTimeAsync(2000))
    await waitFor(() => expect(call).toBe(2))
    await act(() => vi.advanceTimersByTimeAsync(2000))
    await waitFor(() => expect(result.current.data?.data[0].state).toBe("ready"))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(call).toBe(3)
  })

  it("does not poll a settled listing", async () => {
    const http = stubFetch()
    http.route(
      LIST,
      listing(
        NETWORK_ENTRY,
        { ...NETWORK_ENTRY, path: "x.nc", state: "failed", error: "bad" },
        { ...NETWORK_ENTRY, path: "y.record", state: "available", version: null },
      ),
    )
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { result } = renderAppHook(() => useProjectNetworks("p1"), { stub: http })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(http.requests.filter((r) => r.path === LIST)).toHaveLength(1)
  })
})

describe("version-gated record reads", () => {
  const DETAIL = "/api/v1/projects/p1/networks/detail"
  const PATH = NETWORK_ENTRY.path

  it("waits for the listing before fetching the detail", async () => {
    const http = stubFetch()
    let release!: () => void
    const gate = new Promise<void>((resolve) => (release = resolve))
    http.route(LIST, async () => {
      await gate
      return listing(NETWORK_ENTRY)
    })
    http.route(DETAIL, { name: "base" }, 200)
    const { result, client } = renderAppHook(() => useNetworkDetail("p1", PATH), { stub: http })
    await waitFor(() => expect(http.requests.some((r) => r.path === LIST)).toBe(true))
    expect(result.current.fetchStatus).toBe("idle")
    expect(http.requests.some((r) => r.path === DETAIL)).toBe(false)

    release()
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(client.getQueryData(networkKeys.detail("p1", PATH, "v1"))).toEqual({ name: "base" })
  })

  it("fetches again under a new key when the listing's version changes", async () => {
    const http = stubFetch()
    let version = "v1"
    http.route(LIST, () => listing({ ...NETWORK_ENTRY, version }))
    http.route(DETAIL, () => ({ name: `base-${version}` }))
    const { result, client } = renderAppHook(
      () => ({ detail: useNetworkDetail("p1", PATH), listing: useProjectNetworks("p1") }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.detail.data).toEqual({ name: "base-v1" }))

    version = "v2"
    await act(() => result.current.listing.refetch())
    await waitFor(() => expect(result.current.detail.data).toEqual({ name: "base-v2" }))
    expect(http.requests.filter((r) => r.path === DETAIL)).toHaveLength(2)
    expect(client.getQueryData(networkKeys.detail("p1", PATH, "v1"))).toBeUndefined()
  })

  it("keeps the detail disabled when the listing fails", async () => {
    const http = stubFetch()
    http.route(LIST, { detail: "boom" }, 500)
    http.route(DETAIL, { name: "base" }, 200)
    const { result } = renderAppHook(() => useNetworkDetail("p1", PATH, { throwOnError: false }), {
      stub: http,
    })
    await waitFor(() => expect(http.requests.some((r) => r.path === LIST)).toBe(true))
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)))
    expect(result.current.fetchStatus).toBe("idle")
    expect(http.requests.some((r) => r.path === DETAIL)).toBe(false)
  })
})

describe("useNetworkDetail on a network being converted", () => {
  const DETAIL = "/api/v1/projects/p1/networks/detail"
  const PATH = NETWORK_ENTRY.path

  it("asks again every 2s and refreshes the listing when the states differ", async () => {
    const http = stubFetch()
    let state: "available" | "converting" | "ready" = "available"
    const entry = () => ({ ...NETWORK_ENTRY, state, version: state === "ready" ? "v1" : null })
    http.route(LIST, () => listing(entry()))
    let asks = 0
    http.route(DETAIL, () => {
      asks += 1
      if (state === "available") state = "converting"
      else if (asks >= 3) state = "ready"
      return { ...entry(), effective_role: "owner" }
    })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { result } = renderAppHook(
      () => ({ detail: useNetworkDetail("p1", PATH), listing: useProjectNetworks("p1") }),
      { stub: http },
    )

    await waitFor(() => expect(result.current.listing.data?.data[0].state).toBe("converting"))
    await act(() => vi.advanceTimersByTimeAsync(2000))
    await waitFor(() => expect(asks).toBe(2))
    await act(() => vi.advanceTimersByTimeAsync(2000))
    await waitFor(() => expect(result.current.listing.data?.data[0].version).toBe("v1"))
    await waitFor(() => expect(result.current.detail.data?.state).toBe("ready"))
    const settled = asks
    await act(() => vi.advanceTimersByTimeAsync(10_000))
    expect(asks).toBe(settled)
  })

  it("asks again for a failed network once the listing says its file was replaced", async () => {
    const http = stubFetch()
    let state: "failed" | "converting" = "failed"
    const entry = () => ({ ...NETWORK_ENTRY, state, version: null })
    http.route(LIST, () => listing(entry()))
    http.route(DETAIL, () => ({ ...entry(), effective_role: "owner" }))
    const { result } = renderAppHook(
      () => ({ detail: useNetworkDetail("p1", PATH), listing: useProjectNetworks("p1") }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.detail.data?.state).toBe("failed"))

    state = "converting"
    await act(() => result.current.listing.refetch())
    await waitFor(() => expect(result.current.detail.data?.state).toBe("converting"))
  })

  it("keeps no answer of an unconverted record once the record has a version", async () => {
    const http = stubFetch()
    let version: string | null = null
    http.route(LIST, () => listing({ ...NETWORK_ENTRY, version }))
    http.route(DETAIL, () => ({ ...NETWORK_ENTRY, version, effective_role: "owner" }))
    const { result, client } = renderAppHook(
      () => ({ detail: useNetworkDetail("p1", PATH), listing: useProjectNetworks("p1") }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.detail.isSuccess).toBe(true))

    version = "v1"
    await act(() => result.current.listing.refetch())
    await waitFor(() => expect(result.current.detail.data?.version).toBe("v1"))
    await waitFor(() =>
      expect(client.getQueryData(networkKeys.detail("p1", PATH, null))).toBeUndefined(),
    )
  })
})

describe("useComponentData on a network being converted", () => {
  it("refreshes the listing instead of throwing to the boundary", async () => {
    const http = stubFetch()
    const { path } = NETWORK_ENTRY
    http.route(LIST, listing(NETWORK_ENTRY))
    http.route(
      "/api/v1/projects/p1/networks/components/Bus",
      { detail: "being prepared", state: "converting", path },
      409,
    )
    const { result } = renderAppHook(
      () => ({ rows: useComponentData("p1", path, "Bus", {}), list: useProjectNetworks("p1") }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.rows.error).not.toBeNull())
    expect(result.current.rows.isLoading).toBe(true)

    http.route(LIST, listing({ ...NETWORK_ENTRY, state: "converting", version: null }))
    await waitFor(() => expect(result.current.list.data?.data[0].state).toBe("converting"), {
      timeout: 5000,
    })
  })
})

describe("the cache of a record read", () => {
  it.each([
    {
      name: "a component table",
      query: (v: string | null) => componentDataQuery("p1", NETWORK_ENTRY.path, v, "Bus", {}),
    },
    {
      name: "the map's geometry",
      query: (v: string | null) => mapGeoQuery("p1", NETWORK_ENTRY.path, v, "AC"),
    },
    {
      name: "the map's snapshots",
      query: (v: string | null) => mapSnapshotsQuery("p1", NETWORK_ENTRY.path, v),
    },
    {
      name: "the map's sources",
      query: (v: string | null) => networkMapSourcesQuery("p1", NETWORK_ENTRY.path, v, "AC"),
    },
  ])("drops $name of a record without a version", ({ query }) => {
    expect(query(null).gcTime).toBe(0)
    expect(query("v1").gcTime).toBeUndefined()
  })
})

const keys = (invalidated: unknown[][]) => invalidated.map((k) => JSON.stringify(k))

describe("useDeleteNetwork", () => {
  const deleted = () => {
    const http = stubFetch()
    http.route(LIST, { message: "Network deleted" }, 200)
    return http
  }

  it("DELETEs the record by path, refreshes the listing and resets the record's reads", async () => {
    const http = deleted()
    const { result, client } = renderAppHook(() => useDeleteNetwork(), { stub: http })
    const invalidated = recordInvalidations(client)
    const reset = vi.spyOn(client, "resetQueries")
    result.current.mutate({ projectId: "p1", path: "networks/n1.record" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    const request = apiRequests(http).at(-1)
    expect(request).toMatchObject({ method: "DELETE", path: LIST })
    expect(request?.url).toContain("path=networks%2Fn1.record")
    expect(keys(invalidated)).toEqual([`["project-networks","p1"]`])
    expect(reset).toHaveBeenCalledWith({ queryKey: networkKeys.record("p1", "networks/n1.record") })
  })

  it("toasts the server's detail of a refused delete and refreshes and resets nothing", async () => {
    const http = stubFetch()
    http.route(LIST, { detail: "Network is locked" }, 409)
    const { result, client } = renderAppHook(() => useDeleteNetwork(), { stub: http })
    const invalidated = recordInvalidations(client)
    const reset = vi.spyOn(client, "resetQueries")
    result.current.mutate({ projectId: "p1", path: "n1" })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.error).toBeInstanceOf(ApiError)
    expect((result.current.error as ApiError).message).toBe("Network is locked")
    expect(invalidated).toEqual([])
    expect(reset).not.toHaveBeenCalled()
    expect(toasts()).toEqual([{ kind: "error", message: "Network is locked" }])
  })
})

describe("useUploadNetwork", () => {
  const UPLOADED = { path: "networks/grid.nc", state: "converting", name: "grid", origin: "upload" }
  const UPLOAD = "/api/v1/projects/p9/networks/upload"
  const FILE = new File(["netcdf"], "grid.nc")

  it("invalidates the listing once after the POST, reports it as received and does not navigate", async () => {
    const http = stubFetch()
    http.route(UPLOAD, UPLOADED, 202)
    const { result, client } = renderAppHook(
      () => ({ hook: useUploadNetwork(), location: useLocation() }),
      { stub: http },
    )
    const invalidated = recordInvalidations(client)
    result.current.hook.mutate({ file: FILE, projectId: "p9" })

    await waitFor(() => expect(result.current.hook.isSuccess).toBe(true))
    expect(keys(invalidated)).toEqual([`["project-networks","p9"]`])
    expect(toasts()).toEqual([
      {
        kind: "success",
        message: "Import started",
        description: "grid is converting; it appears in the Explorer when ready.",
      },
    ])
    expect(toasts()[0]).not.toHaveProperty("action")
    expect(result.current.location.pathname).toBe("/")
  })

  it("still reports the outcome after the dialog that started it is gone", async () => {
    // The whole non-blocking design rests on this: hook-level callbacks outlive
    // the observer, so closing the dialog mid-upload cannot swallow the result.
    const http = stubFetch()
    http.route(UPLOAD, UPLOADED, 202)
    const { result, unmount } = renderAppHook(() => useUploadNetwork(), { stub: http })
    result.current.mutate({ file: FILE, projectId: "p9" })
    unmount()
    await waitFor(() =>
      expect(toasts()).toEqual([
        {
          kind: "success",
          message: "Import started",
          description: "grid is converting; it appears in the Explorer when ready.",
        },
      ]),
    )
  })
})
