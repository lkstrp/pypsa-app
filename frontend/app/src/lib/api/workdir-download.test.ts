import { describe, expect, it } from "vitest"
import { workdirImageSrc } from "./workdir-download"

describe("workdirImageSrc", () => {
  it("resolves a relative path to the workdir route", () => {
    expect(workdirImageSrc("figures/x.png", "p1")).toBe("/api/v1/projects/p1/workdir/figures/x.png")
  })

  it.each([
    "https://example.com/x.png",
    "http://example.com/x.png",
    "data:image/png;base64,AAAA",
    "/abs.png",
    "//cdn.example.com/x.png",
    "../x.png",
    "a/../../x.png",
    "#frag",
  ])("leaves %s unchanged", (src) => {
    expect(workdirImageSrc(src, "p1")).toBe(src)
  })

  it("leaves a relative path unchanged without a project", () => {
    expect(workdirImageSrc("figures/x.png", undefined)).toBe("figures/x.png")
  })
})
