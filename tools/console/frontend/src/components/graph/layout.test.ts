/** Where the map puts the nodes and edges of a definition. */
import { describe, expect, it } from "vitest"
import { GRAPH_DEFINITION } from "@/test/query-harness"
import { edgeKey, layoutGraph, NODE_HEIGHT, NODE_WIDTH, type GraphLayout } from "./layout"

const EXTRA = {
  ...GRAPH_DEFINITION,
  nodes: [
    ...GRAPH_DEFINITION.nodes,
    { ...GRAPH_DEFINITION.nodes[0], id: "attic", kind: "interactive" as const, entry: false },
    { ...GRAPH_DEFINITION.nodes[0], id: "audit" },
  ],
  edges: [
    ...GRAPH_DEFINITION.edges,
    { source: "chat", target: "audit", type: "spawn" as const, condition: null, blocking: true },
  ],
}

const position = (layout: GraphLayout, id: string) => layout.nodes.find((n) => n.id === id)!

function row(layout: GraphLayout): string[] {
  const top = position(layout, "chat").y
  return layout.nodes
    .filter((n) => n.y === top)
    .sort((a, b) => a.x - b.x)
    .map((n) => n.id)
}

function overlaps(layout: GraphLayout): string[] {
  return layout.nodes.flatMap((a, i) =>
    layout.nodes
      .slice(i + 1)
      .filter((b) => Math.abs(a.x - b.x) < NODE_WIDTH && Math.abs(a.y - b.y) < NODE_HEIGHT)
      .map((b) => `${a.id}/${b.id}`),
  )
}

describe("layoutGraph", () => {
  it.each([
    ["the deployed definition", GRAPH_DEFINITION, ["chat", "study_scope", "study_bundle", "study_change", "study_results"]],
    ["one with extra nodes", EXTRA, ["chat", "study_scope", "study_bundle", "study_change", "study_results", "attic"]],
  ])("orders the row by distance from the entry and overlaps nothing for %s", (_, definition, order) => {
    const layout = layoutGraph(definition)
    expect(row(layout)).toEqual(order)
    expect(overlaps(layout)).toEqual([])
    expect(layout.nodes).toHaveLength(definition.nodes.length)
    for (const n of layout.nodes) {
      expect(n.x - NODE_WIDTH / 2).toBeGreaterThanOrEqual(0)
      expect(n.x + NODE_WIDTH / 2).toBeLessThanOrEqual(layout.width)
      expect(n.y + NODE_HEIGHT / 2).toBeLessThanOrEqual(layout.height)
    }
    for (const n of layout.nodes.filter((n) => !order.includes(n.id))) {
      expect(n.y).toBeGreaterThan(position(layout, "chat").y)
    }
  })

  it("draws a next to the neighbour straight and gives every other next its own arc height", () => {
    const layout = layoutGraph(GRAPH_DEFINITION)
    const path = (source: string, target: string) =>
      layout.edges.find((e) => e.key === edgeKey(source, target, "next"))!.path

    expect(path("chat", "study_scope")).toMatch(/^M[\d.]+,[\d.]+ L[\d.]+,[\d.]+$/)
    const arcs = [
      ["study_scope", "chat"],
      ["study_bundle", "chat"],
      ["study_change", "chat"],
      ["study_results", "chat"],
      ["study_results", "study_bundle"],
      ["study_results", "study_change"],
    ]
    const heights = arcs.map(([source, target]) => {
      const [, control] = /C[\d.-]+,([\d.-]+)/.exec(path(source, target))!
      return Number(control)
    })
    expect(new Set(heights).size).toBe(arcs.length)
    for (const h of heights) expect(h).toBeGreaterThanOrEqual(0)
  })

  it("labels a conditional edge and no other", () => {
    const labels = layoutGraph(GRAPH_DEFINITION).edges.flatMap((e) => (e.label ? [e.label.text] : []))
    expect(labels.sort()).toEqual([
      "if bundle_ready",
      "if came_by_bundle",
      "if came_by_change",
      "if change_ready",
      "if run_settled",
      "if run_settled",
    ])
  })
})
