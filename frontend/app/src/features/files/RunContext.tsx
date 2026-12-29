/** What the run a file was opened from says about it: its jobs and its kept version. */
import { Link } from "react-router"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { isNotFound } from "@/lib/api/errors"
import { fileHref } from "@/lib/api/project-files"
import {
  isTerminalRun,
  useRereadOnSettled,
  useRun,
  useRunFileComparison,
  useRunJobs,
} from "@/lib/api/queries"
import type { RunJob } from "@/lib/api/types"
import { tabHref } from "@/workspace"

const READERS_SHOWN = 5
const QUIET = { throwOnError: false }

export function RunContext({
  projectId,
  path,
  runId,
}: {
  projectId: string
  path: string
  runId: string
}) {
  const run = useRun(runId || undefined, QUIET)
  const live = !!run.data && !isTerminalRun(run.data.status)
  useRereadOnSettled(projectId, live, run.data?.delivery === "pending")
  const jobs = useRunJobs(runId || undefined, live, QUIET)
  const { data: comparison, error } = useRunFileComparison(projectId, path, runId, QUIET)
  // The run id comes from the address, so it may name nothing or another project's run.
  const runUnread = !run.data && !!run.error
  const foreign = !runUnread && run.data?.project_id !== projectId
  if (foreign || isNotFound(run.error)) return null

  // An unread run may be another project's, so its jobs are not shown.
  const runJobs = (!runUnread && jobs.data?.jobs) || []
  const jobsUnread = !runUnread && !jobs.data && !!jobs.error && !isNotFound(jobs.error)
  const producer = runJobs.find((j) => j.outputs?.includes(path))
  const readers = runJobs.filter((j) => j.inputs?.includes(path))
  const differs = comparison?.kept && comparison.differs
  const uncompared = !comparison && !!error && !isNotFound(error)
  const failed = runUnread || jobsUnread || uncompared
  if (!producer && !readers.length && !differs && !failed) return null

  const jobLink = ({ rule, snakemake_job_id: job }: RunJob) => (
    <Link
      key={job}
      to={tabHref({ kind: "run", runId, projectId }, { section: "execution", job: String(job) })}
      className="font-mono underline underline-offset-2 hover:text-foreground"
    >
      {rule} (job {job})
    </Link>
  )

  return (
    <div className="flex flex-col gap-2 text-xs text-muted-foreground">
      {producer && (
        <div className="flex gap-2">
          <span>Produced by</span>
          {jobLink(producer)}
        </div>
      )}
      {readers.length > 0 && (
        <div className="flex flex-wrap gap-x-2 gap-y-1">
          <span>Read by</span>
          {readers.slice(0, READERS_SHOWN).map(jobLink)}
          {readers.length > READERS_SHOWN && <span>and {readers.length - READERS_SHOWN} more</span>}
        </div>
      )}
      {runUnread && <p>The run could not be read.</p>}
      {jobsUnread && <p>The run&apos;s jobs could not be read.</p>}
      {uncompared && <p>The run&apos;s version of this file could not be compared.</p>}
      {differs && (
        <Alert variant="warning" className="text-xs">
          <AlertDescription className="text-xs">
            <p>The run kept a version of this file that is not the project&apos;s current one.</p>
            <a href={fileHref(projectId, path, { at: `run:${runId}`, as: "download" })}>
              Download the run&apos;s version
            </a>
          </AlertDescription>
        </Alert>
      )}
    </div>
  )
}
