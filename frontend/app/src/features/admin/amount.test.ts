import { describe, expect, it } from "vitest"
import { fromMicros, toMicros } from "./amount"

describe("toMicros", () => {
  it.each([
    ["", null],
    ["   ", null],
    ["5", 5_000_000],
    ["7.5", 7_500_000],
    ["0.000001", 1],
    ["0", 0],
    [" 3 ", 3_000_000],
    ["007", 7_000_000],
    ["9007199254.740991", Number.MAX_SAFE_INTEGER],
    ["9007199254.740992", undefined],
    ["0x10", undefined],
    ["1e3", undefined],
    ["1e20", undefined],
    ["0b11", undefined],
    ["0o7", undefined],
    ["+3", undefined],
    ["-1", undefined],
    ["1.2345678", undefined],
    [".5", undefined],
    ["5.", undefined],
    ["1,5", undefined],
    ["1 000", undefined],
    ["abc", undefined],
    ["Infinity", undefined],
  ])("reads %j as %s", (text, micros) => {
    expect(toMicros(text)).toBe(micros)
  })
})

describe("fromMicros", () => {
  it.each([
    [null, ""],
    [7_500_000, "7.5"],
    [5_000_000, "5"],
    [1, "0.000001"],
    [0, "0"],
  ])("formats %s as %j", (micros, text) => {
    expect(fromMicros(micros)).toBe(text)
  })

  it.each([1, 123_456_789, Number.MAX_SAFE_INTEGER])("round-trips %s exactly", (micros) => {
    expect(toMicros(fromMicros(micros))).toBe(micros)
  })
})
