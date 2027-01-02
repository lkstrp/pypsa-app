import type { ReactNode } from "react"
import { QueryClient, QueryClientProvider, skipToken } from "@tanstack/react-query"
import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { z } from "zod"
import { ApiError } from "@/lib/api/errors"
import { NETWORK_ENTRY, stubFetch } from "@/test/query-harness"
import type { LayerInstance, LayerRegistry, LayerTime, LayerType, LoadContext } from "./contract"
import { POLL_INTERVAL, READY_REFETCH_INTERVAL } from "./chart-query"
import { createRegistry } from "./registry-core"
import { useFrameStage, useLoadStage } from "./use-layer-states"

/** Both stages, as `useLayerMap` runs them. */
function useLayerStates(
  registry: LayerRegistry,
  instances: LayerInstance[],
  ctx: LoadContext,
  times: Record<string, LayerTime | null>,
  versions?: Record<string, string | null>,
) {
  const loaded = useLoadStage(registry, instances, ctx, versions)
  return useFrameStage(registry, instances, loaded, times, ctx.projectId)
}

let currentHash = "h1"
const ready = (data: string) => ({ state: "ready" as const, hash: currentHash, data })

const type: LayerType<object, string> = {
  id: "t",
  label: "t",
  source: z.object({ kind: z.literal("file"), path: z.string() }) as never,
  params: z.strictObject({}),
  accepts: () => true,
  load: (source, _params, ctx) =>
    ({
      queryKey: ["layer-test", source.path, ...(ctx.version ? [ctx.version] : [])],
      queryFn: async () => {
        calls.push(source.path)
        const next = responses[source.path]
        if (next instanceof Error) throw next
        if (next !== undefined) return ready(next)
        if (source.path === "boom") throw new Error("boom")
        if (source.path === "live") throw new ApiError(409, "", { state: "live", path: "a.nc" })
        if (source.path === "slow") return new Promise<string>(() => {})
        if (source.path === "gone") return { state: "missing" as const, path: "gone.nc" }
        return ready(`data:${source.path}${ctx.version ? `@${ctx.version}` : ""}`)
      },
      retry: false,
    }) as never,
  build: () => {
    throw new Error("unused")
  },
}
const responses: Record<string, string | Error> = {}
const calls: string[] = []
const registry = createRegistry([type])
const inst = (id: string, path: string): LayerInstance => ({
  id,
  type: "t",
  source: { kind: "file", path } as never,
  params: {},
  visible: true,
})

const timeOf = (label: string): LayerTime => ({
  request: { step: "D", window: null },
  shown: 0,
  exact: true,
  label,
})

const framed: LayerType<object, string, string> = {
  ...(type as unknown as LayerType<object, string, string>),
  id: "f",
  frames: (_data, _p, ctx) => [
    {
      queryKey: ["frame-test", ctx.time?.label],
      queryFn: async () => {
        if (ctx.time?.label === "w2") await new Promise((r) => setTimeout(r, 50))
        return `frame:${ctx.time?.label}`
      },
    } as never,
  ],
}
const framedRegistry = createRegistry([framed as never])
const framedInst: LayerInstance = { ...inst("a", "ok"), type: "f" }

let client: QueryClient
function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe("useLayerStates", () => {
  beforeEach(() => {
    client = new QueryClient()
    calls.length = 0
    for (const k of Object.keys(responses)) delete responses[k]
  })

  const render = (instances: LayerInstance[]) =>
    renderHook(
      () => useLayerStates(registry, instances, { projectId: "p", version: undefined }, {}),
      {
        wrapper,
      },
    )

  it("stays plain ready when a refetch fails with a non-file-state error", async () => {
    const { result } = render([inst("a", "k")])
    await waitFor(() => expect(result.current.a!.kind).toBe("ready"))
    responses.k = new Error("nope")
    await client.refetchQueries()
    await waitFor(() => expect(client.getQueryState(["layer-test", "k"])?.error).toBeTruthy())
    expect(result.current.a).toEqual({ kind: "ready", hash: "h1", data: "data:k" })
  })

  it("loads a layer once the listing has its network ready", async () => {
    const http = stubFetch()
    const list = (state: "converting" | "ready") =>
      http.route("/api/v1/projects/p/networks", {
        data: [{ ...NETWORK_ENTRY, path: "a.record", state }],
      })
    list("converting")
    vi.useFakeTimers({ shouldAdvanceTime: true })
    responses.k = new ApiError(409, "", { state: "converting", path: "a.record" })
    const { result } = render([inst("a", "k")])
    await waitFor(() =>
      expect(result.current.a).toMatchObject({ kind: "state", code: "converting" }),
    )
    await act(() => vi.advanceTimersByTimeAsync(3 * POLL_INTERVAL))
    expect(calls).toEqual(["k"])
    delete responses.k
    list("ready")
    await act(() => vi.advanceTimersByTimeAsync(2 * POLL_INTERVAL))
    await waitFor(() => expect(result.current.a!.kind).toBe("ready"))
    vi.useRealTimers()
  })

  it("keeps data as ready with a notice while a refetch hits a file state, and clears it after", async () => {
    const { result } = render([inst("a", "k")])
    await waitFor(() => expect(result.current.a!.kind).toBe("ready"))
    responses.k = new ApiError(409, "", { state: "live", path: "a.nc" })
    await client.refetchQueries()
    await waitFor(() =>
      expect(result.current.a).toMatchObject({
        kind: "ready",
        data: "data:k",
        notice: { code: "live", text: "A run is live; a.nc is not settled" },
      }),
    )
    delete responses.k
    await client.refetchQueries()
    await waitFor(() =>
      expect(result.current.a).toEqual({ kind: "ready", hash: "h1", data: "data:k" }),
    )
  })

  it("drops the old data while the rewritten network converts", async () => {
    const { result } = render([inst("a", "k")])
    await waitFor(() => expect(result.current.a!.kind).toBe("ready"))
    responses.k = new ApiError(409, "", { state: "converting", path: "a.record" })
    await client.refetchQueries({ queryKey: ["layer-test"] })
    await waitFor(() =>
      expect(result.current.a).toMatchObject({ kind: "state", code: "converting" }),
    )
  })

  it("refreshes the listing while a frame is refused for a converting network", async () => {
    const http = stubFetch()
    http.route("/api/v1/projects/p/networks", {
      data: [{ ...NETWORK_ENTRY, path: "a.record", state: "converting" }],
    })
    const refused: LayerType<object, string, string> = {
      ...framed,
      frames: () => [
        {
          queryKey: ["frame-refused"],
          queryFn: () =>
            Promise.reject(new ApiError(409, "", { state: "converting", path: "a.record" })),
          retry: false,
        } as never,
      ],
    }
    const { result } = renderHook(
      () =>
        useLayerStates(
          createRegistry([refused as never]),
          [framedInst],
          { projectId: "p", version: undefined },
          {},
        ),
      { wrapper },
    )
    await waitFor(() =>
      expect(result.current.a).toMatchObject({ kind: "ready", notice: { code: "converting" } }),
    )
    await waitFor(() => expect(http.requests.length).toBeGreaterThan(0))
  })

  it("maps data to ready, errors to state text and the rest to pending", async () => {
    const instances = [
      inst("a", "ok"),
      inst("b", "boom"),
      inst("c", "live"),
      inst("d", "slow"),
      inst("e", "gone"),
    ]
    const { result } = renderHook(
      () => useLayerStates(registry, instances, { projectId: "p", version: undefined }, {}),
      { wrapper },
    )
    await waitFor(() => {
      expect(result.current.a!.kind).toBe("ready")
      expect(result.current.b!.kind).toBe("state")
      expect(result.current.c!.kind).toBe("state")
      expect(result.current.e!.kind).toBe("missing")
    })
    expect(result.current.a).toEqual({ kind: "ready", hash: "h1", data: "data:ok" })
    expect(result.current.e).toEqual({ kind: "missing", path: "gone.nc" })
    expect(result.current.b).toMatchObject({ text: "boom" })
    expect(result.current.c).toMatchObject({
      text: "A run is live; a.nc is not settled",
      code: "live",
    })
    expect(result.current.d).toEqual({ kind: "pending" })
  })

  it("marks a layer loading while an enabled frame slot has no data, never for a skipped slot", async () => {
    const skipping: LayerType<object, string, string> = {
      ...framed,
      id: "s",
      frames: () => [{ queryKey: ["frame-skip"], queryFn: skipToken } as never],
    }
    const skipRegistry = createRegistry([skipping as never])
    const skipInst: LayerInstance = { ...inst("a", "ok"), type: "s" }
    const skipped = renderHook(
      () => useLayerStates(skipRegistry, [skipInst], { projectId: "p", version: undefined }, {}),
      { wrapper },
    )
    await waitFor(() => expect(skipped.result.current.a).toMatchObject({ kind: "ready" }))
    expect(skipped.result.current.a).not.toHaveProperty("loading")

    const { result, rerender } = renderHook(
      ({ label }: { label: string }) =>
        useLayerStates(
          framedRegistry,
          [framedInst],
          { projectId: "p", version: undefined },
          { a: timeOf(label) },
        ),
      { wrapper, initialProps: { label: "w1" } },
    )
    await waitFor(() => expect(result.current.a).toMatchObject({ kind: "ready", loading: true }))
    await waitFor(() => expect(result.current.a).toMatchObject({ frames: ["frame:w1"] }))
    expect(result.current.a).not.toHaveProperty("loading")
    rerender({ label: "w2" })
    expect(result.current.a).toMatchObject({ frames: ["frame:w1"], loading: true })
    await waitFor(() => expect(result.current.a).toMatchObject({ frames: ["frame:w2"] }))
    expect(result.current.a).not.toHaveProperty("loading")
  })

  it("never carries a slot's previous frame across a different binding", async () => {
    const slotted: LayerType<object, string, string> = {
      ...(type as unknown as LayerType<object, string, string>),
      id: "s",
      frames: (_data, _p, ctx) => {
        const label = ctx.time?.label ?? ""
        return [
          {
            queryKey: ["slot-test", label],
            queryFn: async () => {
              if (label === "b2") await new Promise((r) => setTimeout(r, 50))
              return `frame:${label}`
            },
            binding: label.slice(0, 1),
          } as never,
        ]
      },
    }
    const reg = createRegistry([slotted as never])
    const instance: LayerInstance = { ...inst("a", "ok"), type: "s" }
    const { result, rerender } = renderHook(
      ({ label }: { label: string }) =>
        useLayerStates(
          reg,
          [instance],
          { projectId: "p", version: undefined },
          {
            a: timeOf(label),
          },
        ),
      { wrapper, initialProps: { label: "a1" } },
    )
    await waitFor(() => expect(result.current.a).toMatchObject({ frames: ["frame:a1"] }))
    rerender({ label: "a2" })
    expect(result.current.a).toMatchObject({ frames: ["frame:a1"] })
    await waitFor(() => expect(result.current.a).toMatchObject({ frames: ["frame:a2"] }))
    rerender({ label: "b2" })
    expect((result.current.a as unknown as { frames: unknown[] }).frames).toEqual([undefined])
    await waitFor(() => expect(result.current.a).toMatchObject({ frames: ["frame:b2"] }))
  })

  it("keeps the layer ready with an undefined frame and a notice when a frames query fails", async () => {
    const failing: LayerType<object, string, string> = {
      ...(type as unknown as LayerType<object, string, string>),
      id: "x",
      frames: () => [
        {
          queryKey: ["frame-fail"],
          queryFn: async () => {
            throw new Error("values boom")
          },
          retry: false,
        } as never,
      ],
    }
    const reg = createRegistry([failing as never])
    const instance: LayerInstance = { ...inst("a", "ok"), type: "x" }
    const { result } = renderHook(
      () => useLayerStates(reg, [instance], { projectId: "p", version: undefined }, {}),
      { wrapper },
    )
    await waitFor(() => expect(result.current.a).toMatchObject({ notice: { text: "values boom" } }))
    expect(result.current.a).toMatchObject({ kind: "ready", data: "data:ok", frames: [undefined] })
  })

  it("keeps the last good frame across a failed window until the next one arrives", async () => {
    const flaky: LayerType<object, string, string> = {
      ...(type as unknown as LayerType<object, string, string>),
      id: "k",
      frames: (_data, _p, ctx) => [
        {
          queryKey: ["flaky-test", ctx.time?.label],
          queryFn: async () => {
            if (ctx.time?.label === "w2") throw new Error("w2 boom")
            if (ctx.time?.label === "w3") await new Promise((r) => setTimeout(r, 50))
            return `frame:${ctx.time?.label}`
          },
          retry: false,
        } as never,
      ],
    }
    const reg = createRegistry([flaky as never])
    const instance: LayerInstance = { ...inst("a", "ok"), type: "k" }
    const { result, rerender } = renderHook(
      ({ label }: { label: string }) =>
        useLayerStates(
          reg,
          [instance],
          { projectId: "p", version: undefined },
          {
            a: timeOf(label),
          },
        ),
      { wrapper, initialProps: { label: "w1" } },
    )
    await waitFor(() => expect(result.current.a).toMatchObject({ frames: ["frame:w1"] }))
    rerender({ label: "w2" })
    await waitFor(() => expect(result.current.a).toMatchObject({ notice: { text: "w2 boom" } }))
    rerender({ label: "w3" })
    expect(result.current.a).toMatchObject({ kind: "ready", frames: ["frame:w1"] })
    await waitFor(() => expect(result.current.a).toMatchObject({ frames: ["frame:w3"] }))
  })

  it("lets a healthy slot carry its frame across a window move while another slot fails", async () => {
    const twoSlots: LayerType<object, string, string> = {
      ...(type as unknown as LayerType<object, string, string>),
      id: "m",
      frames: (_data, _p, ctx) => {
        const label = ctx.time?.label ?? ""
        return [
          {
            queryKey: ["two-bad", label],
            queryFn: async () => {
              if (label !== "w1") throw new Error(`${label} boom`)
              return `bad:${label}`
            },
            retry: false,
          } as never,
          {
            queryKey: ["two-good", label],
            queryFn: async () => {
              if (label === "w3") await new Promise((r) => setTimeout(r, 400))
              return `good:${label}`
            },
          } as never,
        ]
      },
    }
    const reg = createRegistry([twoSlots as never])
    const instance: LayerInstance = { ...inst("a", "ok"), type: "m" }
    const { result, rerender } = renderHook(
      ({ label }: { label: string }) =>
        useLayerStates(
          reg,
          [instance],
          { projectId: "p", version: undefined },
          { a: timeOf(label) },
        ),
      { wrapper, initialProps: { label: "w1" } },
    )
    await waitFor(() => expect(result.current.a).toMatchObject({ frames: ["bad:w1", "good:w1"] }))
    rerender({ label: "w2" })
    await waitFor(() => expect(result.current.a).toMatchObject({ notice: { text: "w2 boom" } }))
    expect(result.current.a).toMatchObject({ frames: [undefined, "good:w2"] })
    rerender({ label: "w3" })
    await waitFor(() => expect(result.current.a).toMatchObject({ notice: { text: "w3 boom" } }))
    expect(result.current.a).toMatchObject({ frames: [undefined, "good:w2"] })
    await waitFor(() => expect(result.current.a).toMatchObject({ frames: [undefined, "good:w3"] }))
  })

  it("returns the same record and entries across a re-render with nothing changed", async () => {
    const instances = [inst("a", "ok"), inst("b", "boom")]
    const { result, rerender } = renderHook(
      () => useLayerStates(registry, instances, { projectId: "p", version: undefined }, {}),
      { wrapper },
    )
    await waitFor(() => {
      expect(result.current.a!.kind).toBe("ready")
      expect(result.current.b!.kind).toBe("state")
    })
    const first = result.current
    rerender()
    expect(result.current).toBe(first)
  })

  it("loads an instance with the version of its source path", async () => {
    const { result } = renderHook(
      () =>
        useLayerStates(
          registry,
          [inst("a", "net.nc"), inst("b", "other")],
          { projectId: "p", version: undefined },
          {},
          { "net.nc": "v7" },
        ),
      { wrapper },
    )
    await waitFor(() => {
      expect(result.current.a).toMatchObject({ kind: "ready", data: "data:net.nc@v7" })
      expect(result.current.b).toMatchObject({ kind: "ready", data: "data:other" })
    })
  })

  describe("ready refetch", () => {
    afterEach(() => {
      vi.useRealTimers()
      currentHash = "h1"
    })

    it("refetches a ready layer every READY_REFETCH_INTERVAL and picks up a new hash", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      const { result } = render([inst("a", "ok")])
      await waitFor(() => expect(result.current.a).toMatchObject({ kind: "ready", hash: "h1" }))
      currentHash = "h2"
      await vi.advanceTimersByTimeAsync(READY_REFETCH_INTERVAL + 100)
      await waitFor(() => expect(result.current.a).toMatchObject({ kind: "ready", hash: "h2" }))
    })
  })

  describe("hidden layers", () => {
    afterEach(() => {
      vi.useRealTimers()
    })

    const mountOne = (visible: boolean) =>
      renderHook(
        (p: { visible: boolean }) =>
          useLayerStates(
            registry,
            [{ ...inst("a", "ok"), visible: p.visible }],
            { projectId: "p", version: undefined },
            {},
          ),
        { wrapper, initialProps: { visible } },
      )

    it("loads a hidden layer only once it is switched on", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      const { result, rerender } = mountOne(false)
      await vi.advanceTimersByTimeAsync(5 * 60_000 + 100)
      expect(calls).toEqual([])
      expect(result.current.a).toEqual({ kind: "pending" })
      rerender({ visible: true })
      await waitFor(() => expect(result.current.a).toMatchObject({ kind: "ready" }))
      expect(calls).toEqual(["ok"])
    })

    it("keeps a hidden layer's data and stops polling it", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      const { result, rerender } = mountOne(true)
      await waitFor(() => expect(result.current.a).toMatchObject({ kind: "ready" }))
      rerender({ visible: false })
      await vi.advanceTimersByTimeAsync(5 * 60_000 + 100)
      expect(calls).toEqual(["ok"])
      expect(result.current.a).toEqual({ kind: "ready", hash: "h1", data: "data:ok" })
    })

    it("holds a hidden layer's state across a key change, for the same layer only", async () => {
      const held = { kind: "ready", hash: "h1", data: "data:ok@v1" }
      type Props = {
        visible: boolean
        version: string
        path: string
        projectId: string
        gone?: true
      }
      const first: Props = { visible: true, version: "v1", path: "ok", projectId: "p" }
      const { result, rerender } = renderHook(
        (p: Props) =>
          useLayerStates(
            registry,
            p.gone ? [] : [{ ...inst("a", p.path), visible: p.visible }],
            { projectId: p.projectId, version: undefined },
            {},
            { [p.path]: p.version },
          ),
        { wrapper, initialProps: first },
      )
      await waitFor(() => expect(result.current.a).toEqual(held))
      const hidden: Props = { ...first, visible: false, version: "v2" }
      rerender(hidden)
      expect(result.current.a).toEqual(held)
      expect(calls).toEqual(["ok"])
      const pending = { kind: "pending" }
      for (const other of [
        { ...hidden, path: "other" },
        { ...hidden, projectId: "q" },
        { ...first, version: "v3" },
      ]) {
        rerender(first)
        expect(result.current.a).toEqual(held)
        rerender(other)
        expect(result.current.a).toEqual(pending)
      }
      rerender(first)
      expect(result.current.a).toEqual(held)
      rerender({ ...hidden, gone: true })
      rerender(hidden)
      expect(result.current.a).toEqual(pending)
    })
  })
})
