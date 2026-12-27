/** The context graph as an SVG map, shared by the Graph page and a session's Graph tab. */
import { useId, useMemo, type KeyboardEvent } from "react"
import { cn } from "@/lib/utils"
import {
  edgeKey,
  layoutGraph,
  NODE_HEIGHT,
  NODE_WIDTH,
  type GraphDefinition,
  type GraphEdge,
  type GraphNode,
} from "./layout"

export interface GraphOverlay {
  takenEdges: Set<string>
  visitedNodes: Set<string>
  currentNode?: string
  hotEdge?: string
}

interface GraphMapProps {
  definition: GraphDefinition
  selectedNode?: string
  onSelectNode: (id: string) => void
  overlay?: GraphOverlay
}

type Tone = GraphEdge["type"] | "idle"

const STROKE: Record<Tone, string> = { next: "stroke-primary", spawn: "stroke-c4", idle: "stroke-muted-foreground/40" }
const FILL: Record<Tone, string> = { next: "fill-primary", spawn: "fill-c4", idle: "fill-muted-foreground/40" }

export function GraphMap({ definition, selectedNode, onSelectNode, overlay }: GraphMapProps) {
  const id = useId()
  const layout = useMemo(() => layoutGraph(definition), [definition])
  const nodes = new Map(definition.nodes.map((n) => [n.id, n]))
  const edges = new Map(definition.edges.map((e) => [edgeKey(e.source, e.target, e.type), e]))

  const edgeName = (key: string) => {
    const { source, target, type, blocking, condition } = edges.get(key)!
    return [
      `${type} from ${source} to ${target}`,
      type === "spawn" && (blocking ? "blocking" : "non-blocking"),
      condition && `if ${condition}`,
      overlay && (overlay.takenEdges.has(key) ? "taken" : "not taken"),
      overlay?.hotEdge === key && "selected",
    ]
      .filter(Boolean)
      .join(", ")
  }

  const nodeName = (node: GraphNode) =>
    [
      node.id,
      node.kind,
      node.entry && "entry",
      overlay &&
        (overlay.currentNode === node.id
          ? "current"
          : overlay.visitedNodes.has(node.id)
            ? "visited"
            : "not visited"),
    ]
      .filter(Boolean)
      .join(", ")

  const onKeyDown = (nodeId: string) => (event: KeyboardEvent) => {
    if (event.key !== "Enter" && event.key !== " ") return
    event.preventDefault()
    onSelectNode(nodeId)
  }

  return (
    <div className="flex min-w-0 flex-col gap-2">
      <Legend walk={overlay !== undefined} />
      <div className="overflow-x-auto">
        <svg
          role="group"
          aria-label="Context graph"
          width={layout.width}
          height={layout.height}
          viewBox={`0 0 ${layout.width} ${layout.height}`}
          className="mx-auto block"
        >
          <defs>
            {(Object.keys(FILL) as Tone[]).map((tone) => (
              <marker
                key={tone}
                id={`${id}-${tone}`}
                viewBox="0 0 10 10"
                refX="5"
                refY="5"
                markerWidth="10"
                markerHeight="10"
                markerUnits="userSpaceOnUse"
                orient="auto"
              >
                <path d="M0,0 L10,5 L0,10 z" className={FILL[tone]} />
              </marker>
            ))}
          </defs>
          {layout.edges.map((edge) => {
            const tone: Tone = overlay && !overlay.takenEdges.has(edge.key) ? "idle" : edge.type
            const hot = overlay?.hotEdge === edge.key
            return (
              <g key={edge.key} role="img" aria-label={edgeName(edge.key)}>
                <path
                  d={edge.path}
                  fill="none"
                  className={STROKE[tone]}
                  strokeWidth={hot ? 4 : tone === "idle" ? 1.2 : 1.8}
                  strokeDasharray={edge.type === "spawn" ? "5 4" : undefined}
                  markerEnd={`url(#${id}-${tone})`}
                />
                {edge.label && (
                  <text
                    x={edge.label.x}
                    y={edge.label.y}
                    textAnchor="middle"
                    fontSize={10}
                    className="fill-muted-foreground stroke-background"
                    strokeWidth={3}
                    paintOrder="stroke"
                  >
                    {edge.label.text}
                  </text>
                )}
              </g>
            )
          })}
          {layout.nodes.map(({ id: nodeId, x, y }) => {
            const node = nodes.get(nodeId)!
            const current = overlay?.currentNode === nodeId
            const selected = selectedNode === nodeId
            return (
              <g
                key={nodeId}
                role="button"
                tabIndex={0}
                aria-label={nodeName(node)}
                aria-pressed={selected}
                className="group cursor-pointer outline-none"
                onClick={() => onSelectNode(nodeId)}
                onKeyDown={onKeyDown(nodeId)}
              >
                <rect
                  x={x - NODE_WIDTH / 2}
                  y={y - NODE_HEIGHT / 2}
                  width={NODE_WIDTH}
                  height={NODE_HEIGHT}
                  rx={node.kind === "interactive" ? 6 : NODE_HEIGHT / 2}
                  className={cn(
                    selected ? "fill-accent" : "fill-background",
                    current ? "stroke-c3" : overlay?.visitedNodes.has(nodeId) ? "stroke-foreground" : "stroke-muted-foreground/60",
                    "group-focus-visible:stroke-ring group-focus-visible:stroke-3",
                  )}
                  strokeWidth={current ? 2.5 : selected ? 2 : 1.2}
                />
                <text x={x} y={y - 1} textAnchor="middle" fontSize={12} className="fill-foreground font-mono font-medium">
                  {nodeId}
                </text>
                <text x={x} y={y + 14} textAnchor="middle" fontSize={10} className="fill-muted-foreground">
                  {current ? "current" : node.entry ? `${node.kind} · entry` : node.kind}
                </text>
              </g>
            )
          })}
        </svg>
      </div>
    </div>
  )
}

function Legend({ walk }: { walk: boolean }) {
  const line = (className: string) => <span aria-hidden className={cn("w-6 border-t-2", className)} />
  return (
    <ul aria-label="Legend" className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
      <li className="flex items-center gap-1.5">
        {line("border-primary")}next: hand over
      </li>
      <li className="flex items-center gap-1.5">
        {line("border-c4 border-dashed")}spawn: call, reports back
      </li>
      {walk && (
        <>
          <li className="flex items-center gap-1.5">
            {line("border-muted-foreground/40")}not taken
          </li>
          <li className="flex items-center gap-1.5">
            <span aria-hidden className="size-2 rounded-full bg-c3" />
            current
          </li>
        </>
      )}
      <li>rounded box: interactive · pill: autonomous or job</li>
    </ul>
  )
}
