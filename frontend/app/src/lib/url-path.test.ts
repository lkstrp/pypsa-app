import { describe, expect, it } from "vitest"
import { decodeUrlPath, encodeUrlPath } from "./url-path"

describe("encodeUrlPath", () => {
  it("keeps slashes literal while encoding each segment", () => {
    expect(encodeUrlPath("docs/sub/deep.md")).toBe("docs/sub/deep.md")
    expect(encodeUrlPath("my notes/a b.md")).toBe("my%20notes/a%20b.md")
  })

  it("never turns a slash into %2F", () => {
    expect(encodeUrlPath("a/b/c")).not.toContain("%2F")
  })
})

describe("decodeUrlPath", () => {
  it("decodes a path and leaves a malformed escape as typed", () => {
    expect(decodeUrlPath("my%20notes/a%23b.md")).toBe("my notes/a#b.md")
    expect(decodeUrlPath("bad%E0%A4%A.nc")).toBe("bad%E0%A4%A.nc")
  })
})
