import { useMemo } from "react"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { DetailSkeleton } from "@/components/skeletons"
import { useRunJobs } from "@/lib/api/queries"
import type { RunDelivery, RunJob } from "@/lib/api/types"
import { DataCard } from "./DataCard"
import { useDataFiles, useNetworkPaths } from "./data-card-model"
import { buildRows, producedFiles } from "./timeline-model"

/** A network before its listing says so: a .nc under a networks/ directory. */
const looksLikeNetwork = (path: string) => path.endsWith(".nc") && path.includes("/networks/")

/** Card order: networks first, then by path. */
const inCardOrder = (paths: string[], networkPaths: ReadonlySet<string>) => {
  const rank = (path: string) => Number(networkPaths.has(path) || looksLikeNetwork(path))
  return paths.toSorted((a, b) => rank(b) - rank(a) || a.localeCompare(b))
}

/** The run's produced files from the job graph, last stage first, networks leading each stage. */
export function OutputsTab({
  projectId,
  runId,
  live,
  delivery,
  onOpenJob,
}: {
  projectId: string
  runId: string
  live: boolean
  delivery?: RunDelivery
  onOpenJob: (snakemakeJobId: number) => void
}) {
  const { data, isPending } = useRunJobs(runId, live)
  const jobs: RunJob[] = useMemo(() => data?.jobs ?? [], [data])
  const stages = useMemo(() => producedFiles(jobs), [jobs])
  const networkPaths = useNetworkPaths(projectId)
  const ordered = useMemo(
    () =>
      stages.map((s) => ({
        depth: s.depth,
        paths: inCardOrder(
          s.paths.map((p) => p.path),
          networkPaths,
        ),
      })),
    [stages, networkPaths],
  )
  // The hook reads only the first directories, so it gets the paths in card order.
  const paths = useMemo(() => ordered.flatMap((s) => s.paths), [ordered])
  const files = useDataFiles(projectId, paths, { jobs, live, delivery, runId })
  const fileByPath = useMemo(() => new Map(files.map((f) => [f.path, f])), [files])
  const labels = useMemo(() => new Map(buildRows(jobs).map((r) => [r.depth, r.label])), [jobs])

  if (isPending) return <DetailSkeleton />
  if (stages.length === 0) {
    return (
      <div className="p-4">
        <Empty className="flex-none border-0">
          <EmptyHeader>
            <EmptyTitle>{live ? "No output files yet" : "No output files"}</EmptyTitle>
            <EmptyDescription>
              {live
                ? "Files appear here as jobs produce them."
                : "This run produced no output files."}
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      </div>
    )
  }
  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-6 p-4">
        {ordered.map((stage) => {
          const cards = stage.paths.map((path) => fileByPath.get(path)!)
          return (
            <section key={stage.depth}>
              <h3 className="mb-2 font-mono text-sm font-medium">{labels.get(stage.depth)}</h3>
              <div className="flex flex-wrap gap-3">
                {cards.map((file) => (
                  // The peek's card width.
                  <div key={file.path} className="w-40 shrink-0">
                    <DataCard
                      file={file}
                      runId={runId}
                      projectId={projectId}
                      onOpenProducer={onOpenJob}
                    />
                  </div>
                ))}
              </div>
            </section>
          )
        })}
      </div>
    </ScrollArea>
  )
}
