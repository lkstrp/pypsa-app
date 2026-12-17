/** The batch page, each persona's branch tree with the outcome per leaf. */
import { Link, useParams } from "react-router"
import { Header } from "@/components/shell/Header"
import { Badge } from "@/components/ui/badge"
import type { BatchBranches, BranchView } from "@/lib/api/client"
import { useBatchBranches } from "@/lib/api/queries"
import { errorText } from "@/lib/format"

function LeafBadge({ node }: { node: BranchView }) {
  if (node.state === "cut") return <Badge variant="secondary">cut</Badge>
  if (node.state === "infra" || node.status === "infra") return <Badge className="bg-warning/10 text-warning dark:bg-warning/20">infra</Badge>
  if (node.passed === true) return <Badge className="bg-success/10 text-success dark:bg-success/20">pass</Badge>
  if (node.passed === false) return <Badge variant="destructive">fail</Badge>
  return <Badge variant="secondary">{node.status ?? "pending"}</Badge>
}

function Node({ node }: { node: BranchView }) {
  const isRoot = node.point === "trunk"
  const children = node.children ?? []
  const terminal = children.length === 0
  return (
    <li>
      <div className="flex items-center gap-2 py-0.5">
        <span className="font-mono text-xs whitespace-nowrap">{isRoot ? "trunk" : `${node.point} = ${node.answer}`}</span>
        {terminal && <LeafBadge node={node} />}
        {node.session_id && (
          <Link to={`/sessions/${node.session_id}`} className="text-xs underline underline-offset-2 hover:text-foreground relative after:absolute after:-inset-x-1 after:-inset-y-3 after:content-[''] sm:after:hidden">
            session
          </Link>
        )}
        {(node.reason ?? node.error) && (
          <span className="text-xs text-muted-foreground">{node.reason ?? node.error}</span>
        )}
      </div>
      {!terminal && (
        <ul className="ml-4 border-l border-border pl-3">
          {children.map((child, i) => (
            <Node key={`${child.point}-${child.answer}-${i}`} node={child} />
          ))}
        </ul>
      )}
    </li>
  )
}

function Tree({ entry }: { entry: BatchBranches }) {
  return (
    <section aria-label={`${entry.case_name} trial ${entry.trial_index}`} className="mb-4">
      <h2 className="mb-1 text-sm font-medium">
        {entry.case_name} <span className="text-muted-foreground">trial {entry.trial_index}</span>
      </h2>
      <ul>
        <Node node={entry.tree} />
      </ul>
    </section>
  )
}

export function BatchPage() {
  const { batch = "" } = useParams()
  const { data, error } = useBatchBranches(batch)
  return (
    <div className="flex h-full flex-col">
      <Header
        breadcrumb={
          <>
            <Link to="/schedules" className="text-muted-foreground hover:text-foreground">
              Schedules
            </Link>
            <span className="text-muted-foreground">/</span>
            <span className="mr-3 min-w-0 truncate font-mono text-xs">{batch}</span>
          </>
        }
      />
      <div className="flex-1 overflow-auto p-4">
        {!data ? (
          <p className="text-sm text-muted-foreground">{error ? errorText(error) : "Loading branches…"}</p>
        ) : data.length === 0 ? (
          <p className="text-sm text-muted-foreground">This batch has no branched personas.</p>
        ) : (
          data.map((entry) => <Tree key={`${entry.case_name}-${entry.trial_index}`} entry={entry} />)
        )}
      </div>
    </div>
  )
}
