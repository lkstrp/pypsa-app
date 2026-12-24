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
import type { MapDocument, MapLayerSpec, MapSpec } from "@/lib/api/types"
import { documentKeys } from "@/lib/api/queries"
import { mapDoc, versionInfo } from "@/test/fixtures/documents"
import {
  CONFLICT_MESSAGE,
  discardDraft,
  flushMapDraft,
  hasDraft,
  holdDraft,
  useMapDocStore,
  useMapDoc,
} from "./doc"
import { addLayer } from "./spec"

let http: FetchStub

const layer = (id: string): MapLayerSpec => ({
  id,
  type: "grid",
  source: { kind: "file", path: `${id}.tif` },
  params: {},
  visible: true,
})

const map = (partial: { name?: string; spec?: MapSpec; version?: number } = {}): MapDocument => {
  const { spec, ...rest } = partial
  return mapDoc({ ...rest, ...(spec ? { body: spec } : {}) })
}

const puts = () => http.requests.filter((r) => r.method === "PUT")

function setup(role: "editor" | "viewer" = "editor", client = testQueryClient()) {
  http.route("/api/v1/projects/p1", {
    ...PROJECT,
    id: "p1",
    effective_role: role,
  })
  http.route("/api/v1/projects/p1/documents/m1", (req: { method: string; body: unknown }) =>
    req.method === "PUT" ? map({ version: 2 }) : map(),
  )
  return renderAppHook(() => useMapDoc("p1", "m1"), { stub: http, client })
}

/** An editor's hook once the role and the map have loaded. */
async function ready() {
  const hook = setup()
  await waitFor(() => expect(hook.result.current.editable).toBe(true))
  await waitFor(() => expect(hook.result.current.spec).toBeTruthy())
  return hook
}
const advance = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)))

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
    const body = puts()[0]!.body as {
      version: number
      body: MapSpec
      autosave: boolean
    }
    expect(body.version).toBe(1)
    expect(body.autosave).toBe(true)
    expect(body.body.layers!.map((l) => l.id)).toEqual(["a", "b"])
    expect(body).not.toHaveProperty("name")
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

  it("sends no name on an autosave, so a colleague's rename survives and shows", async () => {
    const { result } = await ready()
    http.route("/api/v1/projects/p1/documents/m1", (req: { method: string }) =>
      req.method === "PUT" ? map({ name: "Renamed by a colleague", version: 2 }) : map(),
    )
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0]!.body).not.toHaveProperty("name")
    await waitFor(() =>
      expect(useMapDocStore.getState().drafts.m1!.name).toBe("Renamed by a colleague"),
    )
  })

  it("takes a colleague's rename from a refetch at the same version, spec untouched", async () => {
    const client = testQueryClient()
    const { result } = setup("editor", client)
    await waitFor(() => expect(result.current.spec).toBeTruthy())
    const spec = useMapDocStore.getState().drafts.m1!.spec
    http.route("/api/v1/projects/p1/documents/m1", map({ name: "Renamed by a colleague" }))
    await act(async () => {
      await client.refetchQueries({ queryKey: documentKeys.detail("m1") })
    })
    await waitFor(() =>
      expect(useMapDocStore.getState().drafts.m1!.name).toBe("Renamed by a colleague"),
    )
    const draft = useMapDocStore.getState().drafts.m1!
    expect(draft.spec).toBe(spec)
    expect(draft.dirty).toBe(false)
    expect(result.current.spec).toBe(spec)
    await advance(5000)
    expect(puts()).toHaveLength(0)
  })

  it("sends the name once, with the save that carries a rename", async () => {
    const { result } = await ready()
    act(() => result.current.rename("Wind"))
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    http.route("/api/v1/projects/p1/documents/m1", (req: { method: string }) =>
      req.method === "PUT" ? map({ name: "Wind", version: 3 }) : map({ name: "Wind" }),
    )
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(2))
    expect(puts()[0]!.body).toMatchObject({ name: "Wind" })
    expect(puts()[1]!.body).not.toHaveProperty("name")
  })

  it("adopts the server copy on a 409 and says so", async () => {
    const theirs = map({
      spec: { version: 1, layers: [layer("theirs")] },
      version: 5,
    })
    const { result } = setup()
    await waitFor(() => expect(result.current.editable).toBe(true))
    await waitFor(() => expect(result.current.spec).toBeTruthy())

    act(() => result.current.update((s) => addLayer(s, layer("mine"))))
    // The route answers every request with one status, so the 409 is a queued reply for the PUT.
    http.reply({ detail: "changed", document: theirs }, 409)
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
          token: 2,
          nameDirty: false,
          projectId: "p1",
          dirty: false,
          saving: false,
        },
      },
    })
    const { result } = setup()
    await waitFor(() =>
      expect(http.requests.some((r) => r.path === "/api/v1/projects/p1/documents/m1")).toBe(true),
    )
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })
    expect(result.current.spec?.layers?.map((l) => l.id)).toEqual(["saved"])
    expect(useMapDocStore.getState().drafts.m1!.token).toBe(2)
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

describe("flushMapDraft", () => {
  it("sends a failing save once and resolves false", async () => {
    const hook = await ready()
    http.route("/api/v1/projects/p1/documents/m1", { detail: "down" }, 503)
    act(() => hook.result.current.update((s) => addLayer(s, layer("a"))))
    await expect(flushMapDraft(hook.client, "m1")).resolves.toBe(false)
    expect(puts()).toHaveLength(1)
  })
})

describe("a refused or failed save", () => {
  it("shows the server's message when a save is refused", async () => {
    const { result } = await ready()
    http.route(
      "/api/v1/projects/p1/documents/m1",
      { detail: "You need the editor role on this project." },
      403,
    )
    act(() => result.current.update((s) => ({ ...s, basemap: "dark" })))
    await advance(700)
    await waitFor(() => expect(toasts().length).toBeGreaterThan(0))
    expect(toasts().map((t) => t.message)).toContain("You need the editor role on this project.")
  })

  it("puts the saved name back when a rename is refused", async () => {
    const { result } = await ready()
    http.route("/api/v1/projects/p1/documents/m1", { detail: "too long" }, 422)
    act(() => result.current.rename("y".repeat(400)))
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    await waitFor(() => expect(useMapDocStore.getState().drafts.m1!.saving).toBe(false))
    expect(useMapDocStore.getState().drafts.m1!.name).toBe("Map")
    expect(useMapDocStore.getState().drafts.m1!.dirty).toBe(false)
  })

  it("keeps a name typed while the refused rename was in flight", async () => {
    const { result } = await ready()
    let answer!: () => void
    const answered = new Promise<void>((resolve) => (answer = resolve))
    http.route(
      "/api/v1/projects/p1/documents/m1",
      async () => {
        await answered
        return { detail: "too long" }
      },
      422,
    )
    act(() => result.current.rename("y".repeat(400)))
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    act(() => result.current.rename("B"))
    answer()
    await waitFor(() => expect(useMapDocStore.getState().drafts.m1!.saving).toBe(false))
    expect(useMapDocStore.getState().drafts.m1!.name).toBe("B")
    expect(useMapDocStore.getState().drafts.m1!.dirty).toBe(true)
  })

  it("retries the dirty draft without a further edit", async () => {
    const { result } = await ready()
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    http.reply({ detail: "unavailable" }, 503)
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(useMapDocStore.getState().drafts.m1!.dirty).toBe(true)

    await advance(60_000)
    expect(puts().length).toBeGreaterThan(1)
  })

  it("stops after three retries of a 5xx", async () => {
    const { result } = await ready()
    http.route("/api/v1/projects/p1/documents/m1", { detail: "down" }, 503)
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    await advance(700)
    await advance(2000)
    await advance(5000)
    await advance(15000)
    await advance(120_000)
    expect(puts()).toHaveLength(4)
    expect(useMapDocStore.getState().drafts.m1!.dirty).toBe(true)
  })

  it("does not retry a 4xx", async () => {
    const { result } = await ready()
    http.route("/api/v1/projects/p1/documents/m1", { detail: "nope" }, 403)
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    await advance(700)
    await advance(60_000)
    expect(puts()).toHaveLength(1)
    expect(toasts().map((t) => t.message)).toContain("nope")
  })

  it("starts the backoff over after a new edit", async () => {
    const { result } = await ready()
    http.route("/api/v1/projects/p1/documents/m1", { detail: "down" }, 503)
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    await advance(700)
    await advance(2000)
    await advance(5000)
    expect(puts()).toHaveLength(3)
    act(() => result.current.update((s) => ({ ...s, basemap: "dark" })))
    await advance(700)
    await advance(2000)
    await advance(5000)
    await advance(15000)
    expect(puts()).toHaveLength(7)
  })
})

describe("a 409", () => {
  it("stores the adopted server copy in the detail cache", async () => {
    const theirs = map({ name: "Theirs", version: 5 })
    const client = testQueryClient()
    const { result } = setup("editor", client)
    await waitFor(() => expect(result.current.editable).toBe(true))
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    http.reply({ detail: "changed", document: theirs }, 409)
    await advance(700)
    await waitFor(() => expect(useMapDocStore.getState().drafts.m1?.token).toBe(5))
    expect(client.getQueryData<MapDocument>(documentKeys.detail("m1"))?.version.number).toBe(5)
  })

  it("matching what was sent adopts the token, keeps the edits and saves again without a toast", async () => {
    const { result } = await ready()
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    const sent = map({ spec: { version: 1, layers: [layer("a")] } })
    http.reply({ detail: "changed", document: { ...sent, version: versionInfo(2) } }, 409)
    http.reply({ ...sent, version: versionInfo(3) })
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(2))
    expect((puts()[1]!.body as { version: number }).version).toBe(2)
    expect(toasts().map((t) => t.message)).not.toContain(CONFLICT_MESSAGE)
    await waitFor(() => expect(useMapDocStore.getState().drafts.m1!.dirty).toBe(false))
    expect(useMapDocStore.getState().drafts.m1!.spec.layers).toHaveLength(1)
  })

  it("matches what was sent when the server fills absent optional keys with null", async () => {
    const { result } = await ready()
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    // The server dumps every optional field, so a picker-added layer comes back with nulls.
    const echoed = { ...layer("a"), name: null, opacity: null }
    const sent = map({
      spec: { version: 1, layers: [echoed] } as unknown as MapSpec,
    })
    http.reply({ detail: "changed", document: { ...sent, version: versionInfo(2) } }, 409)
    http.reply({ ...sent, version: versionInfo(3) })
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(2))
    expect(toasts().map((t) => t.message)).not.toContain(CONFLICT_MESSAGE)
  })
})

describe("a lost response followed by a newer edit", () => {
  it("keeps the newer edit when the 409 copy is our own earlier committed save", async () => {
    const { result } = await ready()
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    // The PUT commits on the server but its response never arrives.
    http.reply(() => {
      throw new TypeError("Failed to fetch")
    })
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    act(() => result.current.update((s) => addLayer(s, layer("b"))))
    const committed = map({ spec: { version: 1, layers: [layer("a")] } })
    http.reply(
      {
        detail: "changed",
        document: { ...committed, version: versionInfo(2) },
      },
      409,
    )
    http.reply(
      map({
        spec: { version: 1, layers: [layer("a"), layer("b")] },
        version: 3,
      }),
    )
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(2))
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(3))
    expect((puts()[2]!.body as { version: number }).version).toBe(2)
    await waitFor(() => expect(useMapDocStore.getState().drafts.m1!.dirty).toBe(false))
    expect(useMapDocStore.getState().drafts.m1!.spec.layers!.map((l) => l.id)).toEqual(["a", "b"])
    expect(toasts().map((t) => t.message)).not.toContain(CONFLICT_MESSAGE)
  })

  it("keeps the newer edit after two lost responses when the 409 copy is the first save", async () => {
    const { result } = await ready()
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    http.reply(() => {
      throw new TypeError("Failed to fetch")
    })
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    act(() => result.current.update((s) => addLayer(s, layer("b"))))
    http.reply(() => {
      throw new TypeError("Failed to fetch")
    })
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(2))
    const committed = map({ spec: { version: 1, layers: [layer("a")] } })
    http.reply(
      {
        detail: "changed",
        document: { ...committed, version: versionInfo(2) },
      },
      409,
    )
    // The retry gets the 409, adopts the token and sends B again.
    await advance(3000)
    await waitFor(() => expect(puts()).toHaveLength(4))
    expect((puts()[3]!.body as { version: number }).version).toBe(2)
    await waitFor(() => expect(useMapDocStore.getState().drafts.m1!.dirty).toBe(false))
    expect(useMapDocStore.getState().drafts.m1!.spec.layers!.map((l) => l.id)).toEqual(["a", "b"])
    expect(toasts().map((t) => t.message)).not.toContain(CONFLICT_MESSAGE)
  })
})

describe("deleting a map whose last save failed", () => {
  it("sends no PUT for the deleted map when its tabs close", async () => {
    const { result, unmount } = await ready()
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    http.reply({ detail: "boom" }, 500)
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(hasDraft("m1")).toBe(true)

    // DeleteMapConfirm closes the map's tabs after the DELETE succeeded.
    http.route("/api/v1/projects/p1/documents/m1", { detail: "Map not found" }, 404)
    const before = toasts().length
    discardDraft("m1")
    unmount()
    await advance(700)

    expect(puts()).toHaveLength(1)
    expect(
      toasts()
        .slice(before)
        .map((t) => t.message),
    ).not.toContain("Could not save the map")
    expect(hasDraft("m1")).toBe(false)
  })
})

describe("a save response arriving after the draft was discarded", () => {
  it("does not recreate the draft or cache the copy on a 409", async () => {
    const client = testQueryClient()
    const { result, unmount } = setup("editor", client)
    await waitFor(() => expect(result.current.editable).toBe(true))
    await waitFor(() => expect(result.current.spec).toBeTruthy())
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    let release!: () => void
    const gate = new Promise<void>((r) => (release = r))
    http.reply(async () => {
      await gate
      return { detail: "changed", document: map({ version: 2 }) }
    }, 409)
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    holdDraft("m1") // a geometry probe still holds the draft
    // DeleteMapConfirm discards the draft, closes the tabs and resets the detail query.
    discardDraft("m1")
    unmount()
    client.removeQueries({ queryKey: documentKeys.detail("m1") })
    expect(hasDraft("m1")).toBe(false)
    release()
    await advance(10)
    expect(hasDraft("m1")).toBe(false)
    expect(client.getQueryData(documentKeys.detail("m1"))).toBeUndefined()
    expect(toasts().map((t) => t.message)).not.toContain(CONFLICT_MESSAGE)
  })

  it("schedules no retry after a transient failure", async () => {
    const { result, unmount } = await ready()
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    let release!: () => void
    const gate = new Promise<void>((r) => (release = r))
    http.reply(async () => {
      await gate
      throw new TypeError("Failed to fetch")
    })
    await advance(700)
    await waitFor(() => expect(puts()).toHaveLength(1))
    holdDraft("m1")
    discardDraft("m1")
    unmount()
    release()
    await advance(20000)
    expect(puts()).toHaveLength(1)
    expect(hasDraft("m1")).toBe(false)
  })
})

describe("beforeunload", () => {
  it("is prevented while a draft is dirty and not once it is saved", async () => {
    const { result } = await ready()
    act(() => result.current.update((s) => addLayer(s, layer("a"))))
    const dirty = new Event("beforeunload", { cancelable: true })
    window.dispatchEvent(dirty)
    expect(dirty.defaultPrevented).toBe(true)

    await advance(700)
    await waitFor(() => expect(useMapDocStore.getState().drafts.m1!.dirty).toBe(false))
    const clean = new Event("beforeunload", { cancelable: true })
    window.dispatchEvent(clean)
    expect(clean.defaultPrevented).toBe(false)
  })
})
