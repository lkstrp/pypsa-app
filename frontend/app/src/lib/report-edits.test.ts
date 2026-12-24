import { describe, expect, it } from "vitest"
import { clearAgentEdit, markAgentEdit, takeAgentEdit } from "./report-edits"

const V1 = 1
const V2 = 2

describe("report edit marks", () => {
  it("matches only the exact version it was marked with", () => {
    markAgentEdit("r-match", V1)
    expect(takeAgentEdit("r-match", V2)).toBe(false)
    expect(takeAgentEdit("r-match", V1)).toBe(true)
  })

  it("is spent by the first match", () => {
    markAgentEdit("r-once", V1)
    expect(takeAgentEdit("r-once", V1)).toBe(true)
    expect(takeAgentEdit("r-once", V1)).toBe(false)
  })

  it("keeps only the latest mark per report", () => {
    markAgentEdit("r-latest", V1)
    markAgentEdit("r-latest", V2)
    expect(takeAgentEdit("r-latest", V1)).toBe(false)
    expect(takeAgentEdit("r-latest", V2)).toBe(true)
  })

  it("keeps reports apart", () => {
    markAgentEdit("r-a", V1)
    expect(takeAgentEdit("r-b", V1)).toBe(false)
    expect(takeAgentEdit("r-a", V1)).toBe(true)
  })

  it("forgets a mark when cleared", () => {
    markAgentEdit("r-clear", V1)
    clearAgentEdit("r-clear")
    expect(takeAgentEdit("r-clear", V1)).toBe(false)
  })

  it("does not match a report that was never marked", () => {
    expect(takeAgentEdit("r-never", V1)).toBe(false)
  })
})
