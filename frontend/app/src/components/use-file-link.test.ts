import { act, renderHook } from "@testing-library/react"
import { beforeEach, expect, it, vi } from "vitest"
import { stubFetch } from "@/test/query-harness"
import { useFileLink } from "./use-file-link"

const LINKS = "/api/v1/projects/p1/files/links"
const LINK = {
  url: "https://f.test/t/x",
  expires_at: "2030-01-01T00:00:00Z",
  source: "current",
  digest: null,
  size: 1,
}
const DOWN = { path: "a.csv", status: 503, code: null, detail: "down" }

beforeEach(() => {
  // jsdom cannot download, so the browser hand-off is a no-op.
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {})
})

it("a slow failed first click does not overwrite a later successful one", async () => {
  const http = stubFetch()
  let failFirst!: () => void
  const firstAnswer = new Promise<void>((r) => (failFirst = r))
  let calls = 0
  http.route(LINKS, async () => {
    if (++calls > 1) return { items: [LINK] }
    await firstAnswer
    return { items: [DOWN] }
  })
  const { result } = renderHook(() => useFileLink("p1"))
  let first!: Promise<void>
  act(() => {
    first = result.current.open("a.csv", { as: "download" })
  })
  await act(() => result.current.open("a.csv", { as: "download" }))
  await act(async () => {
    failFirst()
    await first
  })
  expect(calls).toBe(2)
  expect(result.current.error).toBeNull()
})
