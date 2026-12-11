/** The draft's saving policy: debounced PUT, conflict adoption, silent for viewers. */
import { act, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  PROJECT,
  renderAppHook,
  stubFetch,
  testQueryClient,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import type { MapLayerSpec, MapResponse, MapSpec } from "@/lib/api/types"
import { hasDraft, useMapDocStore, useMapDoc } from "./doc"
import { addLayer } from "./spec"

let http: FetchStub

const layer = (id: string): MapLayerSpec => ({
  id,
  type: "grid",
  source: { kind: "file", path: `${id}.tif` },
  params: {},
  visible: true,
})

const map = (partial: Partial<MapResponse> = {}): MapResponse => ({
  id: "m1",
  name: "Map",
  project_id: "p1",
  spec: { version: 1, layers: [] },
  created_at: "2026-08-04T10:00:00",
  updated_at: "2026-08-04T10:00:00",
  ...partial,
})

const puts = () => http.requests.filter((r) => r.method === "PUT")

function setup(role: "editor" | "viewer" = "editor") {
  http.route("/api/v1/projects/p1", { ...PROJECT, id: "p1", effective_role: role })
  http.route("/api/v1/maps/m1", (req: { method: string; body: unknown }) =>
    req.method === "PUT" ? { ...map(), updated_at: "2026-08-04T10:00:05" } : map(),
  )
  return renderAppHook(() => useMapDoc("m1"), { stub: http, client: testQueryClient() })
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  http = stubFetch()
  useMapDocStore.setState(useMapDocStore.getInitialState())
})

describe("useMapDoc", () => {
  it("coalesces edits into one PUT carrying the last token", async () => {
    const { result } = setup()
    await waitFor(() => expect(result.current.spec).toBeTruthy())
    await waitFor(() => expect(result.current.editable).toBe(true))

    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    act(() => result.current.update((s) => addLayer(s, layer("b"))))
    expect(puts()).toHaveLength(0)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(700)
    })

    await waitFor(() => expect(puts()).toHaveLength(1))
    const body = puts()[0]!.body as { updated_at: string; spec: MapSpec }
    expect(body.updated_at).toBe("2026-08-04T10:00:00")
    expect(body.spec.layers!.map((l) => l.id)).toEqual(["a", "b"])
  })

  it("sends the new name on rename", async () => {
    const { result } = setup()
    await waitFor(() => expect(result.current.editable).toBe(true))
    act(() => result.current.rename("Wind"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(700)
    })
    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0]!.body).toMatchObject({ name: "Wind" })
  })

  it("adopts the server copy on a 409 and says so", async () => {
    const theirs = map({
      spec: { version: 1, layers: [layer("theirs")] },
      updated_at: "2026-08-04T11:00:00",
    })
    const { result } = setup()
    await waitFor(() => expect(result.current.editable).toBe(true))
    await waitFor(() => expect(result.current.spec).toBeTruthy())

    act(() => result.current.update((s) => addLayer(s, layer("mine"))))
    // The route answers every request with one status, so the 409 is a queued reply for the PUT.
    http.reply({ detail: "changed", map: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(700)
    })
    await waitFor(() => expect(result.current.spec?.layers?.map((l) => l.id)).toEqual(["theirs"]))
    expect(toasts().map((t) => t.message)).toContain(
      "Someone else changed this map; your last change was not saved",
    )
    expect(puts()).toHaveLength(1)
  })

  it("keeps a newer clean draft when an older server copy arrives", async () => {
    useMapDocStore.setState({
      drafts: {
        m1: {
          name: "Map",
          spec: { version: 1, layers: [layer("saved")] },
          token: "2026-08-04T10:00:05",
          dirty: false,
          saving: false,
        },
      },
    })
    const { result } = setup()
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/maps/m1")).toBe(true))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })
    expect(result.current.spec?.layers?.map((l) => l.id)).toEqual(["saved"])
    expect(useMapDocStore.getState().drafts.m1!.token).toBe("2026-08-04T10:00:05")
  })

  it("drops the draft when the last view closes, so a later rename uses the list token", async () => {
    const { result, unmount } = setup()
    await waitFor(() => expect(result.current.spec).toBeTruthy())
    expect(hasDraft("m1")).toBe(true)
    unmount()
    await waitFor(() => expect(hasDraft("m1")).toBe(false))
    expect(puts()).toHaveLength(0)
  })

  it("sends a pending edit when the last view closes, then drops the draft", async () => {
    const { result, unmount } = setup()
    await waitFor(() => expect(result.current.editable).toBe(true))
    await waitFor(() => expect(result.current.spec).toBeTruthy())
    act(() => result.current.rename("Wind"))
    unmount()
    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0]!.body).toMatchObject({ name: "Wind" })
    await waitFor(() => expect(hasDraft("m1")).toBe(false))
  })

  it("sends nothing for a viewer", async () => {
    const { result } = setup("viewer")
    await waitFor(() => expect(result.current.spec).toBeTruthy())
    await waitFor(() =>
      expect(http.requests.some((r) => r.path === "/api/v1/projects/p1")).toBe(true),
    )
    expect(result.current.editable).toBe(false)
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    act(() => result.current.rename("X"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000)
    })
    expect(puts()).toHaveLength(0)
    expect(result.current.spec?.layers).toEqual([])
  })
})
