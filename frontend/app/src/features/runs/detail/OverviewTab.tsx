import { useState } from "react"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { DetailSkeleton } from "@/components/skeletons"
import { isTerminalRun, useRunJobs } from "@/lib/api/queries"
import type { RunResponse } from "@/lib/api/types"
import { RunStatusBadge } from "@/components/run-status"
import { FailureBanner } from "./FailureBanner"
import { RunMetaLine } from "./RunMetaLine"
import { StatTiles } from "./StatTiles"

/**
 * The landing section. The run's metadata line, the failure reason when
 * failed and the run's headline stats, so a finished run explains itself before the viewer goes hunting through
 * the other sections.
 */
export function OverviewTab({
  run,
  projectName,
  onOpenSection,
  onShowJob,
}: {
  run: RunResponse
  projectName: string | undefined
  onOpenSection: () => void
  onShowJob: (snakemakeJobId: number) => void
}) {
  const failed = run.status === "FAILED" || run.status === "CRASHED"
  const terminal = isTerminalRun(run.status)
  const { data: jobs, isPending: jobsPending } = useRunJobs(run.id, !terminal)
  const failedJob = run.failed_job
  const job = failedJob
    ? jobs?.jobs?.find((j) => j.snakemake_job_id === failedJob.snakemake_job_id)
    : undefined

  if (jobsPending) return <DetailSkeleton />

  return (
    <ScrollArea className="h-full">
      <div className="flex flex-col gap-4 p-4">
        {run.cancelling && !terminal && (
          <div>
            <RunStatusBadge status={run.status} cancelling />
          </div>
        )}
        <RunMetaLine run={run} projectName={projectName} />
        {run.publish_conflicts && run.publish_conflicts.length > 0 && (
          <div>
            <div className="mb-2 text-sm font-medium">
              The project changed these paths while this run went on. The run&apos;s edits won, a
              file the run deleted kept the project&apos;s change, and a link whose target the merge
              removed was dropped.
            </div>
            <div className="flex flex-wrap gap-1.5">
              {run.publish_conflicts.map((path) => (
                <Badge key={path} variant="outline">
                  <span className="font-mono">{path}</span>
                </Badge>
              ))}
            </div>
          </div>
        )}
        {run.delivery_note && (
          <Alert variant="warning">
            <AlertDescription>
              {run.delivery_note.charAt(0).toUpperCase() + run.delivery_note.slice(1)}
            </AlertDescription>
          </Alert>
        )}
        {run.files_not_applied && run.files_not_applied.length > 0 && (
          <FilesNotApplied paths={run.files_not_applied} />
        )}
        {failed && (
          <FailureBanner run={run} job={job} onOpenLogs={onOpenSection} onShowJob={onShowJob} />
        )}
        <WorkSummary run={run} />
        <StatTiles run={run} jobs={jobs} />
      </div>
    </ScrollArea>
  )
}

const FILES_SHOWN = 5

function FilesNotApplied({ paths }: { paths: string[] }) {
  const rest = paths.slice(FILES_SHOWN)
  const [open, setOpen] = useState(false)
  return (
    <div>
      <div className="flex gap-1.5 text-sm font-medium">
        <span>Files not applied</span>
        <span className="text-muted-foreground">{paths.length}</span>
      </div>
      <div className="mb-2 text-sm text-muted-foreground">
        These files changed in your folder while the run was going, so your version was kept. The
        run&apos;s version stays on the cluster until the next run.
      </div>
      <PathList paths={paths.slice(0, FILES_SHOWN)} />
      {rest.length > 0 && (
        <Collapsible open={open} onOpenChange={setOpen}>
          <CollapsibleContent>
            <PathList paths={rest} />
          </CollapsibleContent>
          <CollapsibleTrigger
            render={<Button variant="ghost" size="xs" className="mt-1 -ml-1.25 px-1" />}
          >
            {open
              ? "Show fewer files"
              : `Show ${rest.length} more ${rest.length === 1 ? "file" : "files"}`}
          </CollapsibleTrigger>
        </Collapsible>
      )}
    </div>
  )
}

function PathList({ paths }: { paths: string[] }) {
  return (
    <ul className="font-mono text-xs break-all">
      {paths.map((path) => (
        <li key={path}>{path}</li>
      ))}
    </ul>
  )
}

/** What the run did: nothing for an up-to-date run, else the computed and cached job counts.
 * Renders nothing when both counts are 0 (for example while a run has no completed jobs yet). */
function WorkSummary({ run }: { run: RunResponse }) {
  const { up_to_date, jobs_computed, cache_hits } = run.work
  if (up_to_date) {
    return <div className="text-sm">Nothing to do: all targets up to date</div>
  }
  if (jobs_computed === 0 && cache_hits === 0) return null
  return (
    <div className="text-sm">
      {jobs_computed} computed, {cache_hits} from cache
    </div>
  )
}
