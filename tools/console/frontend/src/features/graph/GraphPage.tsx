/** The Graph page, a stored definition's map beside the selected node's detail. */
import { useSearchParams } from "react-router"
import { GraphMap } from "@/components/graph/GraphMap"
import { Header } from "@/components/shell/Header"
import { PageHeader } from "@/components/shell/PageHeader"
import { EmptyState, ErrorState, LoadingState, NotFound } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useGraphDefinition, useGraphVersions } from "@/lib/api/queries"
import { formatTimestamp } from "@/lib/format"
import { pathSegment } from "@/lib/segment"
import { NodeDetail } from "./NodeDetail"

const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`

export function GraphPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const versions = useGraphVersions()
  const version = searchParams.get("version")
  const requested = pathSegment(version ?? undefined)
  const malformed = version !== null && requested === null
  const hash = malformed ? undefined : (requested ?? versions.data?.[0]?.hash)
  const definition = useGraphDefinition(hash)

  if (malformed) return <NotFound />

  const data = definition.data
  const node =
    data?.nodes.find((n) => n.id === searchParams.get("node")) ??
    data?.nodes.find((n) => n.entry) ??
    data?.nodes[0]

  const setParam = (key: "version" | "node", value: string) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      next.set(key, value)
      return next
    })
  }

  const items = (versions.data ?? []).map((v, i) => ({
    value: v.hash,
    label: [v.hash.slice(0, 7), formatTimestamp(v.last_seen), i === 0 && "newest"].filter(Boolean).join(" · "),
  }))

  return (
    <div className="flex h-full flex-col">
      <Header />
      <PageHeader title="Graph">
        {data && (
          <>
            <Badge variant="outline">{count(data.nodes.length, "node")}</Badge>
            <Badge variant="outline">{count(data.edges.length, "edge")}</Badge>
          </>
        )}
        {items.length > 0 && (
          <Select value={hash} onValueChange={(v) => v && setParam("version", v)} items={items}>
            <SelectTrigger aria-label="Version" size="sm">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {items.map((item) => (
                <SelectItem key={item.value} value={item.value} className="font-mono">
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      </PageHeader>
      <main className="flex min-h-0 flex-1 flex-col overflow-auto lg:flex-row lg:overflow-hidden">
        {versions.isError && !versions.data ? (
          <ErrorState error={versions.error} refetch={versions.refetch} />
        ) : definition.isError && !data ? (
          <ErrorState error={definition.error} refetch={definition.refetch} />
        ) : versions.data?.length === 0 && !hash ? (
          <div className="p-4">
            <EmptyState>
              No graph definition stored yet. The console fetches one from the app when the first span with a graph hash
              arrives, and its app account must be an admin.
            </EmptyState>
          </div>
        ) : !data || !node ? (
          <LoadingState label="Loading graph…" />
        ) : (
          <>
            <div className="min-w-0 shrink-0 p-3 lg:flex-1 lg:shrink lg:overflow-auto">
              <GraphMap definition={data} selectedNode={node.id} onSelectNode={(id) => setParam("node", id)} />
            </div>
            <aside
              key={node.id}
              aria-label="Node"
              className="shrink-0 border-t border-border lg:w-96 lg:overflow-auto lg:border-t-0 lg:border-l"
            >
              <NodeDetail definition={data} node={node} />
            </aside>
          </>
        )}
      </main>
    </div>
  )
}
