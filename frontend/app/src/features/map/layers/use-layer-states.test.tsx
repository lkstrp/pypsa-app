import type { ReactNode } from "react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { renderHook, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { z } from "zod"
import { ApiError } from "@/lib/api/errors"
import type { LayerInstance, LayerType } from "./contract"
import { createRegistry } from "./registry-core"
import { READY_REFETCH_MS } from "./chart-query"
import { useLayerStates } from "./use-layer-states"

let currentHash = "h1"
const type: LayerType<object, string> = {
  id: "t",
  label: "t",
  source: z.object({ kind: z.literal("file"), path: z.string() }) as never,
  params: z.strictObject({}),
  accepts: () => true,
  load: (source) =>
    ({
      queryKey: ["layer-test", source.path],
      queryFn: async () => {
        if (source.path === "boom") throw new Error("boom")
        if (source.path === "filling")
          throw new ApiError(409, "", { state: "filling", path: "a.nc" })
        if (source.path === "slow") return new Promise<string>(() => {})
        if (source.path === "gone") return { state: "missing" as const, path: "gone.nc" }
        return { state: "ready" as const, hash: currentHash, data: `data:${source.path}` }
      },
      retry: false,
    }) as never,
  build: () => {
    throw new Error("unused")
  },
}
const registry = createRegistry([type])
const inst = (id: string, path: string): LayerInstance => ({
  id,
  type: "t",
  source: { kind: "file", path } as never,
  params: {},
  visible: true,
})

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient()
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe("useLayerStates", () => {
  it("maps data to ready, errors to state text and the rest to pending", async () => {
    const instances = [
      inst("a", "ok"),
      inst("b", "boom"),
      inst("c", "filling"),
      inst("d", "slow"),
      inst("e", "gone"),
    ]
    const { result } = renderHook(() => useLayerStates(registry, instances, { projectId: "p" }), {
      wrapper,
    })
    await waitFor(() => {
      expect(result.current.a!.kind).toBe("ready")
      expect(result.current.b!.kind).toBe("state")
      expect(result.current.c!.kind).toBe("state")
      expect(result.current.e!.kind).toBe("missing")
    })
    expect(result.current.a).toEqual({ kind: "ready", hash: "h1", data: "data:ok" })
    expect(result.current.b).toMatchObject({ text: "boom" })
    expect(result.current.c).toMatchObject({ text: "Fetching a.nc to the hub", code: "filling" })
    expect(result.current.e).toEqual({ kind: "missing", path: "gone.nc" })
    expect(result.current.d).toEqual({ kind: "pending" })
  })

  describe("ready refetch", () => {
    afterEach(() => {
      vi.useRealTimers()
      currentHash = "h1"
    })

    it("refetches a ready layer every READY_REFETCH_MS and picks up a new hash", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      const instances = [inst("a", "ok")]
      const { result } = renderHook(() => useLayerStates(registry, instances, { projectId: "p" }), {
        wrapper,
      })
      await waitFor(() => expect(result.current.a).toMatchObject({ kind: "ready", hash: "h1" }))
      currentHash = "h2"
      await vi.advanceTimersByTimeAsync(READY_REFETCH_MS + 100)
      await waitFor(() => expect(result.current.a).toMatchObject({ kind: "ready", hash: "h2" }))
    })
  })
})
