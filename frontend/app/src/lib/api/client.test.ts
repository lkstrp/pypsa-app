import { afterEach, expect, it, vi } from "vitest"
import { api } from "./client"
import { NetworkError } from "./errors"

afterEach(() => vi.unstubAllGlobals())

it("wraps a fetch rejection in a NetworkError", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")))
  await expect(api.GET("/api/v1/projects/" as never)).rejects.toBeInstanceOf(NetworkError)
})

it("leaves an abort as it is", async () => {
  const abort = new DOMException("aborted", "AbortError")
  vi.stubGlobal("fetch", () => Promise.reject(abort))
  await expect(api.GET("/api/v1/projects/" as never)).rejects.toBe(abort)
})
