import { useRunJobs } from "@/lib/api/queries"
import type { RunSummary } from "@/lib/api/types"

/** Rules running now, from the run's job rows. */
function RunningRules({ runId }: { runId: string }) {
  // A failed read costs only the rule names, not the list around them.
  const { data } = useRunJobs(runId, true, { throwOnError: false })
  const current = [...new Set(data?.jobs.filter((j) => j.status === "RUNNING").map((j) => j.rule))]
  return current.length > 0 ? <> · {current.join(", ")}</> : null
}

/** Done of total jobs, from the run summary, since the job rows hold only scheduled jobs. */
export function RunJobsLine({ run }: { run: RunSummary }) {
  if (!run.total_job_count) return null
  return (
    <>
      {run.jobs_finished ?? 0} of {run.total_job_count} jobs
      <RunningRules runId={run.id} />
    </>
  )
}
