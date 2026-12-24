import { describe, expect, it } from "vitest"
import { hasForbiddenUsernameChar } from "./username-rule"

describe("hasForbiddenUsernameChar", () => {
  it.each(["Jane Doe", "a@b", "a\u200bb"])("refuses %j", (value) => {
    expect(hasForbiddenUsernameChar(value)).toBe(true)
  })

  it.each(["jane", " jane "])("accepts %j", (value) => {
    expect(hasForbiddenUsernameChar(value)).toBe(false)
  })
})
