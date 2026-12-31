import { describe, expect, it } from "vitest"
import { fileHref } from "./api/project-files"
import { decodeUrlPath, encodeUrlPath, hasDotSegment } from "./url-path"

describe("encodeUrlPath", () => {
  it("keeps slashes literal while encoding each segment", () => {
    expect(encodeUrlPath("docs/sub/deep.md")).toBe("docs/sub/deep.md")
    expect(encodeUrlPath("my notes/a b.md")).toBe("my%20notes/a%20b.md")
  })

  it("never turns a slash into %2F", () => {
    expect(encodeUrlPath("a/b/c")).not.toContain("%2F")
  })

  it.each(["../../../store/objects/x", "a/./b", ".."])(
    "keeps the file link of %s below the project's files",
    (path) => {
      const { pathname } = new URL(fileHref("p", path), "http://h")
      expect(pathname.startsWith("/api/v1/projects/p/files/")).toBe(true)
    },
  )

  it("leaves names that only contain dots as they are", () => {
    expect(encodeUrlPath("..a/a..b/.hidden/...")).toBe("..a/a..b/.hidden/...")
  })

  it("does not throw on a lone surrogate", () => {
    expect(encodeUrlPath("a\ud800/b")).toBe("a%EF%BF%BD/b")
  })
})

describe("hasDotSegment", () => {
  it.each([".", "..", "../x", "a/./b", "a/.."])("finds one in %s", (path) => {
    expect(hasDotSegment(path)).toBe(true)
  })

  it.each(["", "a/b", "..a", "a..b", ".hidden", "..."])("finds none in %j", (path) => {
    expect(hasDotSegment(path)).toBe(false)
  })
})

describe("decodeUrlPath", () => {
  it("decodes a path and leaves a malformed escape as typed", () => {
    expect(decodeUrlPath("my%20notes/a%23b.md")).toBe("my notes/a#b.md")
    expect(decodeUrlPath("bad%E0%A4%A.nc")).toBe("bad%E0%A4%A.nc")
  })
})
