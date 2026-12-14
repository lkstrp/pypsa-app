import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { api } from "./api/client"
import {
  installEvidence,
  recordApiFailure,
  resetEvidenceForTests,
  snapshotEvidence,
} from "./evidence"

const realConsoleError = console.error

describe("evidence", () => {
  let original: ReturnType<typeof vi.fn>

  beforeEach(() => {
    original = vi.fn()
    console.error = original as unknown as typeof console.error
    resetEvidenceForTests()
    installEvidence()
  })

  afterEach(() => {
    resetEvidenceForTests()
    console.error = realConsoleError
    vi.unstubAllGlobals()
  })

  it("keeps the last 50 API failures", () => {
    for (let i = 0; i < 60; i++) {
      recordApiFailure({ method: "GET", path: `/api/v1/x/${i}`, status: 500, request_id: null })
    }
    const { api_failures } = snapshotEvidence()
    expect(api_failures).toHaveLength(50)
    expect(api_failures[0].path).toBe("/api/v1/x/10")
    expect(api_failures[49].path).toBe("/api/v1/x/59")
  })

  it("records console.error and still calls the original", () => {
    console.error("boom", { a: 1 }, new Error("inner"))
    expect(original).toHaveBeenCalledOnce()
    const [entry] = snapshotEvidence().client_errors
    expect(entry.kind).toBe("console")
    expect(entry.message).toContain("boom")
    expect(entry.message).toContain("inner")
    expect(Number.isNaN(Date.parse(entry.at))).toBe(false)
  })

  it("is idempotent", () => {
    installEvidence()
    installEvidence()
    console.error("once")
    expect(original).toHaveBeenCalledOnce()
    expect(snapshotEvidence().client_errors).toHaveLength(1)
  })

  it("records window errors and unhandled rejections", () => {
    window.dispatchEvent(new ErrorEvent("error", { message: "kaput", error: new Error("kaput") }))
    const rejection = new Event("unhandledrejection") as Event & { reason: unknown }
    rejection.reason = new Error("nope")
    window.dispatchEvent(rejection)
    const kinds = snapshotEvidence().client_errors.map((e) => [e.kind, e.message])
    expect(kinds).toEqual([
      ["error", "kaput"],
      ["rejection", "Error: nope"],
    ])
  })

  it("cuts a message to 2000 characters and caps the ring at 50", () => {
    console.error("x".repeat(5000))
    expect(snapshotEvidence().client_errors[0].message).toHaveLength(2000)
    for (let i = 0; i < 60; i++) console.error(`e${i}`)
    expect(snapshotEvidence().client_errors).toHaveLength(50)
  })

  it("records a 500 with its request id, without the query, and skips a 200", async () => {
    vi.stubGlobal("fetch", async (request: Request) =>
      request.url.endsWith("/ok")
        ? new Response("{}", { status: 200 })
        : new Response("{}", { status: 500, headers: { "X-Request-ID": "req-1" } }),
    )
    await api.GET("/api/v1/ok" as never, {} as never)
    await api.POST("/api/v1/broken?token=secret" as never, { body: { a: 1 } } as never)
    expect(snapshotEvidence().api_failures).toEqual([
      expect.objectContaining({
        method: "POST",
        path: "/api/v1/broken",
        status: 500,
        request_id: "req-1",
      }),
    ])
  })
})
