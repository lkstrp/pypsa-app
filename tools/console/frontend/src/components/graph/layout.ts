/** The context graph map's layout, computed since an older definition may hold other nodes. */
import type { components } from "@/lib/api/schema"

export type GraphDefinition = components["schemas"]["GraphDefinition"]
export type GraphNode = components["schemas"]["GraphNode"]
export type GraphEdge = components["schemas"]["GraphEdge"]

export const NODE_WIDTH = 150
export const NODE_HEIGHT = 46

const MARGIN = 16
const ROW_GAP = 100
const LOWER_GAP = 24
const LOWER_DROP = 150
const ARC_BASE = 48
const ARC_STEP = 32
/** Room an arrowhead needs before the node it points at. */
const ARROW = 5

interface Point {
  x: number
  y: number
}

export interface LaidOutEdge {
  key: string
  source: string
  target: string
  type: GraphEdge["type"]
  path: string
  label?: Point & { text: string }
}

export interface GraphLayout {
  width: number
  height: number
  /** Node centres, in the definition's order. */
  nodes: (Point & { id: string })[]
  edges: LaidOutEdge[]
}

export function edgeKey(source: string, target: string, type: string): string {
  return `${source}>${target}:${type}`
}

const byId = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0)

/** The interactive node ids, nearest to the entry over `next` edges first, unreachable ones last. */
function rowOrder({ nodes, edges }: GraphDefinition): string[] {
  const distance = new Map(nodes.filter((n) => n.entry).map((n) => [n.id, 0]))
  // Map iteration visits entries added on the way, which makes this a breadth-first walk.
  for (const [id, steps] of distance) {
    for (const e of edges) {
      if (e.type === "next" && e.source === id && !distance.has(e.target)) distance.set(e.target, steps + 1)
    }
  }
  const rank = (id: string) => distance.get(id) ?? nodes.length
  return nodes
    .filter((n) => n.kind === "interactive")
    .map((n) => n.id)
    .sort((a, b) => rank(a) - rank(b) || byId(a, b))
}

/** Centres for one line of nodes, each as near its wished x as the others allow. */
function spread(wished: { id: string; x: number }[]): Map<string, number> {
  const pitch = NODE_WIDTH + LOWER_GAP
  const start = (group: { ids: string[]; sum: number }) =>
    Math.max(MARGIN + NODE_WIDTH / 2, group.sum / group.ids.length)
  const groups: { ids: string[]; sum: number }[] = []
  for (const { id, x } of [...wished].sort((a, b) => a.x - b.x || byId(a.id, b.id))) {
    // `sum` adds up where each member wants its group to start, its x minus its offset.
    let group = { ids: [id], sum: x }
    let previous = groups.at(-1)
    while (previous && start(previous) + previous.ids.length * pitch > start(group)) {
      groups.pop()
      group = {
        ids: [...previous.ids, ...group.ids],
        sum: previous.sum + group.sum - group.ids.length * previous.ids.length * pitch,
      }
      previous = groups.at(-1)
    }
    groups.push(group)
  }
  return new Map(groups.flatMap((g) => g.ids.map((id, i) => [id, start(g) + i * pitch] as const)))
}

export function layoutGraph(definition: GraphDefinition): GraphLayout {
  const row = rowOrder(definition)
  const column = new Map(row.map((id, i) => [id, i]))
  const rowX = (i: number) => MARGIN + NODE_WIDTH / 2 + i * (NODE_WIDTH + ROW_GAP)

  const isStraight = (e: GraphEdge) =>
    e.type === "next" && column.get(e.target) === (column.get(e.source) ?? NaN) + 1
  const span = (e: GraphEdge) => Math.abs(column.get(e.target)! - column.get(e.source)!)
  // Shortest arcs lowest, so a longer one passes over them.
  const arcs = definition.edges
    .filter((e) => e.type === "next" && !isStraight(e) && column.has(e.source) && column.has(e.target))
    .sort((a, b) => span(a) - span(b) || column.get(a.source)! - column.get(b.source)!)
  const arcHeight = (i: number) => ARC_BASE + i * ARC_STEP

  const top = MARGIN + (arcs.length ? arcHeight(arcs.length - 1) : 0)
  const rowY = top + NODE_HEIGHT / 2
  const positions = new Map<string, Point>(row.map((id, i) => [id, { x: rowX(i), y: rowY }]))

  const middle = (rowX(0) + rowX(Math.max(row.length - 1, 0))) / 2
  const lower = spread(
    definition.nodes
      .filter((n) => !column.has(n.id))
      .map(({ id }) => {
        const callers = definition.edges.flatMap((e) => {
          const at = e.target === id ? column.get(e.source) : undefined
          return at === undefined ? [] : [rowX(at)]
        })
        const x = callers.length ? callers.reduce((a, b) => a + b, 0) / callers.length : middle
        return { id, x }
      }),
  )
  for (const [id, x] of lower) positions.set(id, { x, y: rowY + LOWER_DROP })

  const condition = (e: GraphEdge, x: number, y: number) =>
    e.condition ? { x, y, text: `if ${e.condition}` } : undefined

  const edges = definition.edges.flatMap((e): LaidOutEdge[] => {
    const a = positions.get(e.source)
    const b = positions.get(e.target)
    if (!a || !b) return []
    const base = { key: edgeKey(e.source, e.target, e.type), source: e.source, target: e.target, type: e.type }

    if (isStraight(e)) {
      const path = `M${a.x + NODE_WIDTH / 2},${a.y} L${b.x - NODE_WIDTH / 2 - ARROW},${b.y}`
      return [{ ...base, path, label: condition(e, (a.x + b.x) / 2, a.y - 7) }]
    }

    const arc = arcs.indexOf(e)
    if (arc >= 0) {
      const direction = Math.sign(column.get(e.target)! - column.get(e.source)!)
      // Arcs arriving from one side fan out over the target's top edge, the longest outermost.
      const inner = arcs
        .slice(0, arc)
        .filter((o) => o.target === e.target && Math.sign(column.get(o.target)! - column.get(o.source)!) === direction)
      const x1 = a.x + direction * 20
      const x2 = b.x - direction * (40 - Math.min(inner.length, 4) * 18)
      const y = top
      const control = y - arcHeight(arc)
      const path = `M${x1},${y} C${x1},${control} ${x2},${control} ${x2},${y - ARROW}`
      return [{ ...base, path, label: condition(e, (x1 + x2) / 2, y - arcHeight(arc) * 0.75 - 4) }]
    }

    if (a.y === b.y) {
      const y = a.y + NODE_HEIGHT / 2
      const control = y + ARC_BASE
      const path = `M${a.x},${y} C${a.x},${control} ${b.x},${control} ${b.x},${y + ARROW}`
      return [{ ...base, path, label: condition(e, (a.x + b.x) / 2, control) }]
    }

    const down = Math.sign(b.y - a.y)
    const shift = Math.max(-58, Math.min(58, (b.x - a.x) * 0.22))
    const x1 = a.x + shift
    const y1 = a.y + (down * NODE_HEIGHT) / 2
    const x2 = b.x - shift * 0.7
    const y2 = b.y - down * (NODE_HEIGHT / 2 + ARROW)
    const path = `M${x1},${y1} L${x2},${y2}`
    return [{ ...base, path, label: condition(e, x1 + (x2 - x1) * 0.3, y1 + (y2 - y1) * 0.3) }]
  })

  const nodes = definition.nodes.map(({ id }) => ({ id, ...positions.get(id)! }))
  const lowest = Math.max(...nodes.map((n) => n.y), rowY)
  return {
    width: Math.max(...nodes.map((n) => n.x), 0) + NODE_WIDTH / 2 + MARGIN,
    height: lowest + NODE_HEIGHT / 2 + ARC_BASE,
    nodes,
    edges,
  }
}
