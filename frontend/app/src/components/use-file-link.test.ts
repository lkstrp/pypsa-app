import { act, renderHook } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"
import { followLink, type LinkError } from "@/lib/api/project-files"
import { useFileLink } from "./use-file-link"

vi.mock("@/lib/api/project-files", async (orig) => ({
  ...(await orig<typeof import("@/lib/api/project-files")>()),
  followLink: vi.fn(),
}))
const follow = vi.mocked(followLink)
afterEach(() => vi.resetAllMocks())

it("a slow failed first click does not overwrite a later successful one", async () => {
  let failFirst!: (e: LinkError) => void
  follow
    .mockImplementationOnce(() => new Promise((r) => (failFirst = r)))
    .mockResolvedValueOnce(null)
  const { result } = renderHook(() => useFileLink("p1"))
  let first!: Promise<void>
  act(() => {
    first = result.current.open("a.csv", { as: "download" })
  })
  await act(() => result.current.open("a.csv", { as: "download" }))
  await act(async () => {
    failFirst({ path: "a.csv", status: 503, code: null, detail: "down" })
    await first
  })
  expect(result.current.error).toBeNull()
})
