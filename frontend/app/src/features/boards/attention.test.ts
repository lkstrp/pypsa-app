/** `revealChartRef` opens the scope's tab in the background and flags the board's section. */
import { beforeEach, describe, expect, it } from "vitest"
import type { ChartRefPart } from "@/lib/api/types"
import { useLayoutStore } from "@/workspace"
import { resetAttention, useAttention } from "@/workspace/attention"
import { stageKeys } from "@/workspace/layout/test-support"
import { revealChartRef } from "./attention"

const part = (kind: "results" | "inputs" | "compare", id: string): ChartRefPart => ({
  type: "chart-ref",
  project_id: "p1",
  scope_kind: kind,
  scope_id: id,
  entry_id: "e1",
  title: "T",
  gist: "",
})

beforeEach(() => {
  resetAttention()
  useLayoutStore.setState(useLayoutStore.getInitialState())
  useLayoutStore.getState().setActiveProject("p1")
})

describe("revealChartRef", () => {
  it("opens an inputs tab in the background and flags inputs", () => {
    revealChartRef(part("inputs", "test"))
    expect(stageKeys("p1")).toEqual(["inputs:test"])
    expect(useAttention.getState().unseen["inputs:p1/test"]).toEqual(["inputs"])
  })

  it("opens the run tab for a compare ref and flags compare", () => {
    revealChartRef(part("compare", "r1"))
    expect(useAttention.getState().unseen["run:r1"]).toEqual(["compare"])
  })

  it("opens a network tab in the background and flags results", () => {
    revealChartRef(part("results", "n.record"))
    expect(useAttention.getState().unseen["network:n.record"]).toEqual(["results"])
  })
})
