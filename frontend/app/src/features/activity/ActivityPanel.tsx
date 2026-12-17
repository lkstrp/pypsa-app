import { useMemo } from "react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { RunStatusDot } from "@/components/run-status"
import { Row, EmptyList } from "@/components/list-rows"
import { DateTime } from "@/components/date-time"
import { isTerminalRun, useProjectRuns, useRunJobs } from "@/lib/api/queries"
import type { RunListResponse } from "@/lib/api/types"
import { runLabel } from "@/lib/run-label"
import { useAuth } from "@/lib/stores/auth"
import { useEntryDrag, type TabDescriptor } from "@/workspace"

type RunItem = RunListResponse["data"][number]

/** Running and queued runs first, each group newest first as the list already is. */
function activityOrder(runs: readonly RunItem[]): RunItem[] {
  const live = runs.filter((r) => !isTerminalRun(r.status))
  return [...live, ...runs.filter((r) => isTerminalRun(r.status))]
}

/** Rules running now, from the run's job rows. */
function RunningRules({ runId }: { runId: string }) {
  const { data } = useRunJobs(runId, true)
  const current = [...new Set(data?.jobs.filter((j) => j.status === "RUNNING").map((j) => j.rule))]
  return current.length > 0 ? <> · {current.join(", ")}</> : null
}

/** Done of total jobs, from the run summary, since the job rows hold only scheduled jobs. */
function JobsLine({ run }: { run: RunItem }) {
  if (!run.total_job_count) return null
  return (
    <>
      {run.jobs_finished ?? 0} of {run.total_job_count} jobs
      <RunningRules runId={run.id} />
    </>
  )
}

function ActivityRow({
  run,
  desc,
  onOpen,
}: {
  run: RunItem
  desc: TabDescriptor
  onOpen: () => void
}) {
  const ref = useEntryDrag<HTMLDivElement>(desc)
  const label = runLabel(run.configfile, run.workflow)
  const running = run.status === "RUNNING"
  return (
    <div ref={ref}>
      <Row
        onClick={onOpen}
        icon={<RunStatusDot status={run.status} cancelling={run.cancelling} />}
        label={label}
        subtitle={running ? <JobsLine run={run} /> : undefined}
        title={label}
        trailing={
          <span className="text-2xs text-muted-foreground">
            <DateTime value={run.created_at} />
          </span>
        }
      />
    </div>
  )
}

/** The project's runs, live ones first. */
export function ActivityPanel(props: { projectId: string; onOpen: (desc: TabDescriptor) => void }) {
  // Its own boundary, so a failed first load stays in the panel instead of replacing the shell.
  return (
    <QueryBoundary resetKey={props.projectId} notFound={null}>
      <ActivityBody {...props} />
    </QueryBoundary>
  )
}

function ActivityBody({
  projectId,
  onOpen,
}: {
  projectId: string
  onOpen: (desc: TabDescriptor) => void
}) {
  const { runsEnabled } = useAuth()
  const { data } = useProjectRuns(projectId, { enabled: runsEnabled })
  const runs = useMemo(() => activityOrder(data?.data ?? []), [data])
  if (!runsEnabled) return <EmptyList>Runs are not enabled on this server</EmptyList>
  if (data && runs.length === 0) return <EmptyList>No runs yet</EmptyList>
  return (
    <div className="flex h-full min-h-0 flex-col overflow-y-auto py-2">
      {runs.map((run) => {
        const desc: TabDescriptor = { kind: "run", runId: run.id, projectId }
        return <ActivityRow key={run.id} run={run} desc={desc} onOpen={() => onOpen(desc)} />
      })}
    </div>
  )
}
