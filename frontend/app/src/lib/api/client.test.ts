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

it("sends an expired session to login with the full address to return to", async () => {
  const assign = vi.fn()
  vi.stubGlobal("location", {
    origin: "http://localhost:3000",
    href: "http://localhost:3000/projects/A?tab=1#v2/report.r1",
    pathname: "/projects/A",
    search: "?tab=1",
    hash: "#v2/report.r1",
    assign,
  })
  vi.stubGlobal("fetch", () =>
    Promise.resolve(Response.json({ detail: "Not authenticated" }, { status: 401 })),
  )
  await api.GET("/api/v1/projects/" as never)
  expect(assign).toHaveBeenCalledExactlyOnceWith(
    "/login?next=%2Fprojects%2FA%3Ftab%3D1%23v2%2Freport.r1",
  )
})
