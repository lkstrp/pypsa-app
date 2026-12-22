import { describe, expect, it } from "vitest"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { chartStyle } from "./style"

describe("chartStyle", () => {
  it("is one frozen object per scheme", () => {
    expect(chartStyle(true)).toBe(chartStyle(true))
    expect(chartStyle(true)).not.toBe(chartStyle(false))
    expect(Object.isFrozen(chartStyle(false))).toBe(true)
  })

  it.each([false, true])("carries the scheme's chart colours (dark: %s)", (isDark) => {
    const style = chartStyle(isDark)
    expect(style.isDark).toBe(isDark)
    expect(style.colors).toMatchObject(chartTheme(isDark))
    expect(style.colors.none).toBe("transparent")
  })
})
