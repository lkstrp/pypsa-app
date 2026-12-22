import { describe, expect, it } from "vitest"
import { scopeTab } from "./scope"

describe("scopeTab", () => {
  it("points a results scope at its network tab's results section", () => {
    expect(scopeTab("results", "p", "a.nc")).toEqual({
      desc: { kind: "network", projectId: "p", path: "a.nc" },
      section: "results",
    })
  })

  it("points an inputs scope at its inputs tab's inputs section", () => {
    expect(scopeTab("inputs", "p", "test")).toEqual({
      desc: { kind: "inputs", projectId: "p", run: "test" },
      section: "inputs",
    })
  })

  it("points a compare scope at its run tab's compare section", () => {
    expect(scopeTab("compare", "p", "r1")).toEqual({
      desc: { kind: "run", projectId: "p", runId: "r1" },
      section: "compare",
    })
  })
})
