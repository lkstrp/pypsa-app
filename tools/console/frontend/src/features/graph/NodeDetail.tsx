/** Everything a definition declares about one node. */
import type { ReactNode } from "react"
import type { GraphDefinition, GraphEdge, GraphNode } from "@/components/graph/layout"
import { Badge } from "@/components/ui/badge"
import { renderMarkdown } from "@/lib/markdown"

const fields = (model: GraphNode["accepts"]) => model && `${model.name}: ${model.fields.join(", ")}`

function edgeLine(edge: GraphEdge, end: string) {
  return [
    `${edge.type} ${end}`,
    edge.condition && `if ${edge.condition}`,
    edge.type === "spawn" && (edge.blocking ? "blocking" : "non-blocking"),
  ]
    .filter(Boolean)
    .join(", ")
}

function Section({ title, items }: { title: string; items: string[] }) {
  return (
    <section className="flex flex-col gap-1">
      <h3 className="text-xs font-medium text-muted-foreground">{title}</h3>
      {items.length ? (
        <ul className="flex flex-col gap-0.5 font-mono text-xs">
          {items.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-muted-foreground">none</p>
      )}
    </section>
  )
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 font-mono break-words">{children}</dd>
    </>
  )
}

export function NodeDetail({ definition, node }: { definition: GraphDefinition; node: GraphNode }) {
  const out = definition.edges.filter((e) => e.source === node.id)
  const into = definition.edges.filter((e) => e.target === node.id)
  return (
    <div className="flex flex-col gap-3 p-3 text-sm">
      <h2 className="font-mono font-semibold">{node.id}</h2>
      {node.description && <p>{node.description}</p>}
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        <Row label="kind">{node.entry ? `${node.kind}, entry` : node.kind}</Row>
        {node.tier && <Row label="tier">{node.tier}</Row>}
        {node.model && <Row label="model when fetched">{node.model}</Row>}
        <Row label="accepts">{fields(node.accepts) ?? "none"}</Row>
        <Row label="reports">{fields(node.report) ?? "none"}</Row>
      </dl>
      <Section title="Facts" items={node.facts} />
      <Section title="Writes" items={node.writes} />
      <section className="flex flex-col gap-1">
        <h3 className="text-xs font-medium text-muted-foreground">Tool families</h3>
        <div className="flex flex-wrap gap-1">
          {node.tools.map((tool) => (
            <Badge key={tool} variant="outline" className="font-mono">
              {tool}
            </Badge>
          ))}
          {!node.tools.length && <p className="text-xs text-muted-foreground">none</p>}
        </div>
      </section>
      <Section title="Edges out" items={out.map((e) => edgeLine(e, `to ${e.target}`))} />
      <Section title="Edges in" items={into.map((e) => edgeLine(e, `from ${e.source}`))} />
      {/* The prose is hard-wrapped at the source, so its line breaks are undone here. */}
      <section className="flex flex-col gap-1 border-t border-border pt-3 [&_li]:whitespace-normal [&_p]:whitespace-normal">
        {node.prose ? (
          renderMarkdown(node.prose)
        ) : (
          <p className="text-muted-foreground">
            {node.kind === "job" ? "A job node has no prose." : "This node has no prose."}
          </p>
        )}
      </section>
    </div>
  )
}
