/** The exact `adjustMessage` chat messages the backend family text quotes. */
import { describe, expect, it } from "vitest"
import { adjustMessage } from "./adjust"

const target = { address: "chart:c1", place: "report:r1#charts/d1", title: "Capacity" }

describe("adjustMessage", () => {
  it("names the chart alone for a change everywhere", () => {
    expect(adjustMessage(target, "group by carrier", "everywhere")).toBe(
      'Adjust the chart "Capacity" (chart chart:c1): group by carrier',
    )
  })

  it("adds the place for a change only here", () => {
    expect(adjustMessage(target, "stack it", "here")).toBe(
      'Adjust the chart "Capacity" (chart chart:c1, scope report:r1#charts/d1): stack it',
    )
  })
})

describe("adjustMessage for a table", () => {
  it("names the table and its address", () => {
    expect(
      adjustMessage(
        { kind: "table", address: "table:t1", title: "Costs" },
        "add losses",
        "everywhere",
      ),
    ).toBe('Adjust the table "Costs" (table table:t1): add losses')
  })
})
