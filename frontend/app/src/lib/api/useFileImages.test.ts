import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { mintLinks } from "./project-files"
import { useFileImages } from "./useFileImages"

vi.mock("./project-files", async (orig) => ({
  ...(await orig<typeof import("./project-files")>()),
  mintLinks: vi.fn(),
}))
const mint = vi.mocked(mintLinks)

const link = (url: string) => ({
  url,
  expires_at: "2030-01-01T00:00:00Z",
  source: "current" as const,
  digest: null,
  size: 1,
})
afterEach(() => vi.resetAllMocks())

describe("useFileImages", () => {
  it("mints a report's images in one batch", async () => {
    mint.mockResolvedValue([link("https://a/1"), link("https://a/2")])
    const { result } = renderHook(() => useFileImages("p1", ["a.png", "b.svg"]))
    await waitFor(() => expect(result.current.srcs.get("b.svg")).toBe("https://a/2"))
    expect(result.current.srcs.get("a.png")).toBe("https://a/1")
    expect(mint).toHaveBeenCalledTimes(1)
    expect(mint).toHaveBeenCalledWith("p1", [
      { path: "a.png", as: "inline", at: "" },
      { path: "b.svg", as: "inline", at: "" },
    ])
  })

  it("does not mint again for the same set of paths", async () => {
    mint.mockResolvedValue([link("https://a/1")])
    const { result, rerender } = renderHook(() => useFileImages("p1", ["a.png"]))
    await waitFor(() => expect(result.current.srcs.size).toBe(1))
    rerender()
    expect(mint).toHaveBeenCalledTimes(1)
  })

  it("re-mints on the first error and gives up on the second", async () => {
    mint.mockResolvedValueOnce([link("https://a/1")]).mockResolvedValueOnce([link("https://a/2")])
    const { result } = renderHook(() => useFileImages("p1", ["a.png"]))
    await waitFor(() => expect(result.current.srcs.get("a.png")).toBe("https://a/1"))
    await act(() => result.current.onError("a.png"))
    expect(result.current.srcs.get("a.png")).toBe("https://a/2")
    await act(() => result.current.onError("a.png"))
    expect(mint).toHaveBeenCalledTimes(2)
    expect(result.current.srcs.get("a.png")).toBe("https://a/2")
  })

  it("falls back to the 307 route when a path gets no link", async () => {
    mint.mockResolvedValue([{ status: 404, path: "a.png", detail: "gone" }])
    const { result } = renderHook(() => useFileImages("p1", ["a.png"]))
    await waitFor(() =>
      expect(result.current.srcs.get("a.png")).toMatch(/\/files\/a\.png\?as=inline$/),
    )
  })

  it("gives a restored image a fresh mint and a fresh retry", async () => {
    mint
      .mockResolvedValueOnce([link("https://a/1")])
      .mockResolvedValueOnce([link("https://a/2")])
      .mockResolvedValueOnce([link("https://a/3")])
      .mockResolvedValueOnce([link("https://a/4")])
    const { result, rerender } = renderHook(({ paths }) => useFileImages("p1", paths), {
      initialProps: { paths: ["a.png"] },
    })
    await waitFor(() => expect(result.current.srcs.get("a.png")).toBe("https://a/1"))
    await act(() => result.current.onError("a.png"))
    rerender({ paths: [] })
    expect(result.current.srcs.has("a.png")).toBe(false)
    rerender({ paths: ["a.png"] })
    await waitFor(() => expect(result.current.srcs.get("a.png")).toBe("https://a/3"))
    // The restored node's link expired meanwhile: it fails and may re-mint again.
    await act(() => result.current.onError("a.png"))
    expect(mint).toHaveBeenCalledTimes(4)
    expect(result.current.srcs.get("a.png")).toBe("https://a/4")
  })

  it("marks a re-mint that returns the same URL so the image reloads", async () => {
    mint.mockResolvedValue([link("https://a/1")])
    const { result } = renderHook(() => useFileImages("p1", ["a.png"]))
    await waitFor(() => expect(result.current.srcs.get("a.png")).toBe("https://a/1"))
    expect(result.current.retries.get("a.png") ?? 0).toBe(0)
    await act(() => result.current.onError("a.png"))
    expect(mint).toHaveBeenCalledTimes(2)
    expect(result.current.srcs.get("a.png")).toBe("https://a/1")
    expect(result.current.retries.get("a.png")).toBe(1)
  })

  it("an obsolete mint of a removed-and-restored path does not overwrite the newer one", async () => {
    let releaseA!: () => void
    mint
      .mockImplementationOnce(
        () => new Promise((res) => (releaseA = () => res([link("https://a/old")]))),
      )
      .mockResolvedValueOnce([link("https://a/new")])
    const { result, rerender } = renderHook(({ paths }) => useFileImages("p1", paths), {
      initialProps: { paths: ["a.png"] },
    })
    rerender({ paths: [] })
    rerender({ paths: ["a.png"] })
    await waitFor(() => expect(result.current.srcs.get("a.png")).toBe("https://a/new"))
    await act(async () => releaseA())
    expect(result.current.srcs.get("a.png")).toBe("https://a/new")
  })
})
