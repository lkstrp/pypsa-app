import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, type FetchStub } from "@/test/query-harness"
import { downloadFile, fileHref, followLink, mintLinks, fileImageSrc } from "./project-files"

const PID = "11111111-1111-1111-1111-111111111111"
const LINKS = `/api/v1/projects/${PID}/files/links`

let http: FetchStub
let clicks: string[]
let tabs: string[]

beforeEach(() => {
  http = stubFetch()
  clicks = []
  tabs = []
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    ;(this.target === "_blank" ? tabs : clicks).push(this.href)
  })
})
afterEach(() => vi.restoreAllMocks())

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

  it("leaves a path unchanged without a project", () => {
    expect(fileImageSrc("a.png", undefined)).toBe("a.png")
  })
})

describe("mintLinks", () => {
  it("posts the items and returns the per-item answers", async () => {
    const item = {
      url: "https://f/x",
      expires_at: "2030-01-01T00:00:00Z",
      source: "current" as const,
      digest: null,
      size: 1,
    }
    http.route(LINKS, { items: [item] })
    const out = await mintLinks(PID, [{ path: "a.txt", as: "download", at: "" }])
    expect(out).toEqual([item])
    expect(http.last()?.body).toEqual({
      items: [{ path: "a.txt", as: "download", at: "" }],
    })
  })
})

describe("downloadFile", () => {
  it("starts the browser download from the minted url", async () => {
    http.route(LINKS, {
      items: [
        {
          url: "https://f.test/t/a.txt",
          expires_at: "2030-01-01T00:00:00Z",
          source: "current",
          digest: null,
          size: 1,
        },
      ],
    })
    expect(await downloadFile(PID, "a.txt")).toBeNull()
    expect(clicks).toEqual(["https://f.test/t/a.txt"])
  })

  it("opens a text link in a new tab instead of downloading it", async () => {
    http.route(
      LINKS,
      {
        items: [
          {
            url: "https://f.test/t/a.log",
            expires_at: "2030-01-01T00:00:00Z",
            source: "current",
            digest: null,
            size: 1,
          },
        ],
      },
      200,
    )
    expect(await followLink(PID, "a.log", { at: "run:r1", as: "text" })).toBeNull()
    expect(http.last()?.body).toEqual({
      items: [{ path: "a.log", at: "run:r1", as: "text" }],
    })
    expect(tabs).toEqual(["https://f.test/t/a.log"])
    expect(clicks).toEqual([])
  })

  it("mints a folder as a zip at the given version", async () => {
    http.route(LINKS, {
      items: [
        {
          url: "https://f.test/t/r.zip",
          expires_at: "2030-01-01T00:00:00Z",
          source: "current",
          digest: null,
          size: 1,
        },
      ],
    })
    await downloadFile(PID, "results", { at: "run:r1", zip: true })
    expect(http.last()?.body).toEqual({
      items: [{ path: "results", at: "run:r1", as: "zip" }],
    })
  })

  it.each([
    [404, "run_version_gone"],
    [500, "blob_corrupt"],
    [404, "blob_gone"],
    [409, null],
    [404, null],
  ])("returns the item error %s %s without downloading", async (status, code) => {
    const error = { path: "a.txt", status, code, detail: "nope" }
    http.route(LINKS, { items: [error] })
    expect(await downloadFile(PID, "a.txt")).toEqual(error)
    expect(clicks).toEqual([])
  })

  it("turns a failed batch (503) into an error carrying its status", async () => {
    http.route(LINKS, { detail: "File host is down" }, 503)
    expect(await downloadFile(PID, "a.txt")).toMatchObject({
      path: "a.txt",
      status: 503,
      detail: "File host is down",
    })
    expect(clicks).toEqual([])
  })
})
