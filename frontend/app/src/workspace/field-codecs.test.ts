/** The URL field codecs, `list()` being the one with room for mistakes. */
import { describe, expect, it } from "vitest"
import { camera, itemId, list } from "./field-codecs"

describe("list", () => {
  const codec = list()

  it("round-trips members that contain the separator", () => {
    const members = ["Line:", "Link:H2, blue", "a%b"]
    const raw = codec.format(members)
    expect(raw.split(",")).toHaveLength(3)
    expect(codec.parse(raw)).toEqual(members)
  })

  it("keeps order, drops empties and duplicates", () => {
    expect(codec.format(["b", "", "a", "b"])).toBe("b,a")
    expect(codec.parse("b,,a,b")).toEqual(["b", "a"])
  })

  it("formats the empty list as an empty string and parses it back", () => {
    expect(codec.format([])).toBe("")
    expect(codec.parse("")).toEqual([])
  })

  it("rejects a member with a malformed escape instead of throwing", () => {
    expect(codec.parse("a,%E0")).toBeNull()
  })
})

describe("camera", () => {
  it("round-trips a quantized camera", () => {
    const raw = camera.format({ center: [10.12345, 50.98765], zoom: 6.44 })
    expect(raw).toBe("10.123,50.988,6.4")
    expect(camera.parse(raw)).toEqual({ center: [10.123, 50.988], zoom: 6.4 })
    expect(camera.format(null)).toBe("")
  })

  it("refuses a malformed or out-of-range camera", () => {
    expect(camera.parse("10.1,50.2")).toBeNull()
    expect(camera.parse("10.1,91,5")).toBeNull()
  })
})

describe("itemId", () => {
  it.each(["fig-1", "a.b_c", "7", "A".repeat(100)])("accepts %s", (id) => {
    expect(itemId.parse(id)).toBe(id)
  })

  it.each(["", "-a", ".a", "a b", "a/b", "a,b", "A".repeat(101)])("rejects %j", (id) => {
    expect(itemId.parse(id)).toBeNull()
  })
})
