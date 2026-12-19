import { useMemo, useState } from "react"
import { FlyoutHint } from "@/components/flyout-hint"
import { Progress } from "@/components/ui/progress"
import { Toggle } from "@/components/ui/toggle"
import { percentOf } from "@/lib/format"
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

type StatusFilter = "running" | "failed" | "finished"

const FILTERS: readonly { id: StatusFilter; label: string }[] = [
  { id: "running", label: "Running" },
  { id: "failed", label: "Failed" },
  { id: "finished", label: "Finished" },
]

/** The chip a run falls under: queued runs count as running, a crash as failed. */
function statusGroup(status: string): StatusFilter {
  if (!isTerminalRun(status)) return "running"
  return status === "FAILED" || status === "CRASHED" ? "failed" : "finished"
}

const GROUP_HEADINGS: Record<StatusFilter, string> = {
  running: "Running and queued",
  failed: "Needs you",
  finished: "Finished",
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
        label={<span className="font-mono">{label}</span>}
        subtitle={running ? <JobsLine run={run} /> : undefined}
        title={label}
        trailing={
          <span className="text-2xs text-muted-foreground">
            <DateTime value={run.created_at} />
          </span>
        }
      />
      {running && !!run.total_job_count && (
        <Progress
          value={percentOf(run.jobs_finished, run.total_job_count)}
          aria-label={`${label} progress`}
          className="pr-3 pb-1.5 pl-9"
        />
      )}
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
  const [filter, setFilter] = useState<StatusFilter | null>(null)
  const runs = useMemo(() => data?.data ?? [], [data])
  if (!runsEnabled) return <EmptyList>Runs are not enabled on this server</EmptyList>
  if (!data) return null
  if (runs.length === 0) return <EmptyList>No runs yet</EmptyList>
  const shown = runs.filter((r) => filter === null || statusGroup(r.status) === filter)
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div
        className="flex shrink-0 flex-wrap gap-1.25 px-3 py-2"
        role="group"
        aria-label="Filter by status"
      >
        <Toggle
          variant="chip"
          size="sm"
          shape="pill"
          pressed={filter === null}
          onPressedChange={() => setFilter(null)}
        >
          All
        </Toggle>
        {FILTERS.map((f) => (
          <Toggle
            key={f.id}
            variant="chip"
            size="sm"
            shape="pill"
            pressed={filter === f.id}
            onPressedChange={(on) => setFilter(on ? f.id : null)}
          >
            {f.label}
          </Toggle>
        ))}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto pb-2">
        {shown.length === 0 && <EmptyList>Nothing matches</EmptyList>}
        {FILTERS.map(({ id }) => {
          const group = shown.filter((r) => statusGroup(r.status) === id)
          if (group.length === 0) return null
          return (
            <div key={id} className="flex flex-col" role="group" aria-labelledby={`activity-${id}`}>
              <div
                id={`activity-${id}`}
                className="px-3 pt-2 pb-0.5 text-xs font-medium text-muted-foreground"
              >
                {GROUP_HEADINGS[id]}
              </div>
              {group.map((run) => {
                const desc: TabDescriptor = { kind: "run", runId: run.id, projectId }
                return (
                  <ActivityRow key={run.id} run={run} desc={desc} onOpen={() => onOpen(desc)} />
                )
              })}
            </div>
          )
        })}
      </div>
      <FlyoutHint>
        {data.meta.total} {data.meta.total === 1 ? "run" : "runs"} in this project · click opens the
        run in the focused pane
      </FlyoutHint>
    </div>
  )
}
