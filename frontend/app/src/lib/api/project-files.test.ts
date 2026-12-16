import { describe, expect, it } from "vitest"
import { fileHref, fileImageSrc, workdirImagePath } from "./project-files"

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
