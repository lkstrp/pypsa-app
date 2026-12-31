import { describe, expect, it, vi } from "vitest"
import { fileHref, fileImageSrc, readFileHead, workdirImagePath } from "./project-files"

const PID = "11111111-1111-1111-1111-111111111111"

describe("fileHref", () => {
  it("encodes each segment and keeps the slashes", () => {
    expect(fileHref(PID, "a b/c#d.png")).toBe(`/api/v1/projects/${PID}/files/a%20b/c%23d.png`)
  })

  it("carries at and as as query parameters", () => {
    expect(fileHref(PID, "x.log", { at: "run:r 1", as: "text" })).toBe(
      `/api/v1/projects/${PID}/files/x.log?at=run%3Ar+1&as=text`,
    )
  })
})

describe("fileImageSrc", () => {
  it("resolves a relative path to the inline file route", () => {
    expect(fileImageSrc("figures/x.png", PID)).toBe(
      `/api/v1/projects/${PID}/files/figures/x.png?as=inline`,
    )
  })

  it.each(["https://e.com/x.png", "data:image/png;base64,AA", "/abs.png", "../x.png", "#f"])(
    "leaves %s unchanged",
    (src) => expect(fileImageSrc(src, PID)).toBe(src),
  )

  it.each(["./figures/x.png", "figures/./x.png"])("drops the dot segment of %s", (src) =>
    expect(fileImageSrc(src, PID)).toBe(`/api/v1/projects/${PID}/files/figures/x.png?as=inline`),
  )

  it("leaves a path unchanged without a project", () => {
    expect(fileImageSrc("a.png", undefined)).toBe("a.png")
  })
})

describe("workdirImagePath", () => {
  it("returns a relative path and rejects the rest", () => {
    expect(workdirImagePath("figures/x.png")).toBe("figures/x.png")
    for (const src of ["", "a/../b.png", "/abs.png", "https://e.com/x.png", "#f"])
      expect(workdirImagePath(src)).toBeNull()
  })
})

describe("readFileHead", () => {
  const serve = (chunks: string[], status = 200) => {
    const cancel = vi.fn()
    let next = 0
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (next < chunks.length) controller.enqueue(new TextEncoder().encode(chunks[next++]))
        else controller.close()
      },
      cancel,
    })
    const fetch = vi.fn(async () => new Response(body, { status }))
    vi.stubGlobal("fetch", fetch)
    return { fetch, cancel }
  }
  const read = (limit: number) => readFileHead(PID, "a.txt", limit, new AbortController().signal)

  it("returns a file within the limit whole, asking for text and no range", async () => {
    const { fetch } = serve(["ab\n", "cd"])
    await expect(read(5)).resolves.toEqual({ text: "ab\ncd", cut: false })
    expect(fetch).toHaveBeenCalledWith(`/api/v1/projects/${PID}/files/a.txt?as=text`, {
      signal: expect.any(AbortSignal),
    })
  })

  it("cancels the stream at the limit and drops the cut last line", async () => {
    const { cancel } = serve(["one\ntwo\n", "three\n", "four\n"])
    await expect(read(10)).resolves.toEqual({ text: "one\ntwo", cut: true })
    expect(cancel).toHaveBeenCalled()
  })

  it("keeps the head of a file that has no line break", async () => {
    serve(["abcdé"])
    await expect(read(5)).resolves.toEqual({ text: "abcd", cut: true })
  })

  it("throws on a refused read", async () => {
    serve(["nope"], 404)
    await expect(read(5)).rejects.toThrow("404")
  })
})
