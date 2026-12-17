import { describe, expect, it } from "vitest"
import { ApiError } from "@/lib/api/client"
import { createQueryClient, shouldRetry } from "./queryClient"

describe("shouldRetry", () => {
  it("retries a failed fetch once", () => {
    expect(shouldRetry(0, new TypeError("network"))).toBe(true)
    expect(shouldRetry(1, new TypeError("network"))).toBe(false)
  })

  it("does not retry a 4xx", () => {
    expect(shouldRetry(0, new ApiError(404, "missing"))).toBe(false)
  })

  it("is the console client's query default", () => {
    expect(createQueryClient().getDefaultOptions().queries?.retry).toBe(shouldRetry)
  })
})
