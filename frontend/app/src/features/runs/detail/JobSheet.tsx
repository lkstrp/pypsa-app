import { useEffect, useMemo, useState, type ReactNode } from "react"
import { Copy } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Separator } from "@/components/ui/separator"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { DateTime } from "@/components/date-time"
import { RunStatusBadge } from "@/components/run-status"
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { copyToClipboard } from "@/lib/clipboard"
import type { RunJob, RunResponse } from "@/lib/api/types"
import { formatEventValue, formatMb, formatSeconds } from "@/lib/format"
import type { ExecutionState } from "../scratch"
import { DataCard } from "./DataCard"
import { useDataFiles, type DataFile } from "./data-card-model"
import {
  causeClassBadge,
  formatWildcards,
  jobDuration,
  jobLogHref,
  requestedMb,
  scopeLines,
  type TaggedLine,
} from "./timeline-model"

export type SheetTab = Exclude<ExecutionState["sheet"], "">

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  )
}

function FoldedText({ trigger, text }: { trigger: string; text: string }) {
  return (
    <Collapsible>
      <CollapsibleTrigger render={<Button variant="ghost" size="xs" className="px-1" />}>
        {trigger}
      </CollapsibleTrigger>
      <CollapsibleContent>
        <pre className="mt-1 max-h-60 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">
          {text}
        </pre>
      </CollapsibleContent>
    </Collapsible>
  )
}

function Mono({ children }: { children: ReactNode }) {
  return <span className="font-mono text-xs">{children}</span>
}

function Summary({ job, now }: { job: RunJob; now: number }) {
  const causeBadge = causeClassBadge(job.cause_class)
  const noBenchmark = job.max_rss_mb === null || job.max_rss_mb === undefined
  const resources = Object.entries(job.resources ?? {})
  const tracebackLines = job.traceback ? job.traceback.split("\n").length : 0
  return (
    <div className="flex flex-col gap-5">
      <dl className="grid grid-cols-fields gap-x-6 gap-y-1.5 text-sm">
        {(causeBadge || job.cause) && (
          <Row label="Cause">
            <span className="flex flex-wrap items-center gap-2">
              {causeBadge && <Badge variant={causeBadge.variant}>{causeBadge.label}</Badge>}
              {job.cause && <Mono>{job.cause}</Mono>}
            </span>
          </Row>
        )}
        {job.scheduler_job_id && (
          <Row label="Scheduler job">
            <Mono>{job.scheduler_job_id}</Mono>
          </Row>
        )}
        <Row label="Cache">
          {job.cache === "HIT"
            ? "hit"
            : job.cache === "STORED"
              ? "stored"
              : job.status === "COMPLETED"
                ? "not cacheable"
                : "–"}
        </Row>
        <Row label="Reason">{job.reason ?? "–"}</Row>
        <Row label="Duration">{formatSeconds(jobDuration(job, now))}</Row>
        <Row label="Requested memory">{formatMb(requestedMb(job))}</Row>
        <Row label="Peak memory">
          {noBenchmark ? (
            <span className="text-muted-foreground">No benchmark</span>
          ) : (
            formatMb(job.max_rss_mb)
          )}
        </Row>
        <Row label="CPU time">{formatSeconds(job.cpu_seconds)}</Row>
        <Row label="Threads">{job.threads ?? "–"}</Row>
        {resources.length > 0 && (
          <Row label="Resources">
            <Mono>
              {resources
                .map(([k, v]) => `${formatEventValue(k)}=${formatEventValue(v)}`)
                .join(", ")}
            </Mono>
          </Row>
        )}
        {job.log_path && (
          <Row label="Log file">
            <Mono>{job.log_path}</Mono>
          </Row>
        )}
        {job.benchmark_path && (
          <Row label="Benchmark">
            <Mono>{job.benchmark_path}</Mono>
          </Row>
        )}
        <Row label="Started">
          <DateTime value={job.started_at} />
        </Row>
        <Row label="Finished">
          <DateTime value={job.finished_at} />
        </Row>
      </dl>
      {job.status === "FAILED" && (job.error_message || job.traceback) && (
        <div className="flex flex-col gap-2 text-sm">
          <span className="text-xs font-medium text-muted-foreground">Error</span>
          {job.error_message && (
            <Card variant="fault" className="px-3 py-2 font-mono text-xs text-destructive">
              {job.error_message}
            </Card>
          )}
          {job.traceback && (
            <FoldedText trigger={`Show traceback (${tracebackLines} lines)`} text={job.traceback} />
          )}
        </div>
      )}
    </div>
  )
}

function TwoUp({
  title,
  files,
  runId,
  projectId,
}: {
  title: string
  files: DataFile[]
  runId: string
  projectId: string
}) {
  return (
    <section className="flex flex-col gap-1.5" aria-label={title}>
      <h3 className="text-xs font-medium text-muted-foreground">{title}</h3>
      {files.length === 0 ? (
        <p className="text-xs text-muted-foreground">None</p>
      ) : (
        <div className="grid grid-cols-2 gap-2">
          {files.map((file) => (
            <DataCard key={file.path} file={file} runId={runId} projectId={projectId} />
          ))}
        </div>
      )}
    </section>
  )
}

function DataTab({
  job,
  jobs,
  run,
  live,
  active,
}: {
  job: RunJob
  jobs: RunJob[]
  run: RunResponse
  live: boolean
  active: boolean
}) {
  const inputs = useMemo(() => (active ? (job.inputs ?? []) : []), [active, job])
  const outputs = useMemo(() => (active ? (job.outputs ?? []) : []), [active, job])
  const paths = useMemo(() => [...inputs, ...outputs], [inputs, outputs])
  const files = useDataFiles(run.project_id, paths, {
    jobs,
    live,
    delivery: run.delivery,
    runId: run.id,
  })
  return (
    <div className="flex flex-col gap-4">
      <TwoUp
        title="Inputs"
        files={files.slice(0, inputs.length)}
        runId={run.id}
        projectId={run.project_id}
      />
      <TwoUp
        title="Outputs"
        files={files.slice(inputs.length)}
        runId={run.id}
        projectId={run.project_id}
      />
    </div>
  )
}

function LogTab({
  run,
  job,
  lines,
  dropped,
  loading,
}: {
  run: RunResponse
  job: RunJob
  lines: TaggedLine[]
  dropped: number
  loading: boolean
}) {
  const own = useMemo(() => scopeLines(lines, new Set([job.snakemake_job_id])), [lines, job])
  const logHref = jobLogHref(run.project_id, run.id, job.log_path ?? "")
  const emptyCopy = dropped > 0 ? "No loaded log lines for this job." : "No log lines for this job."
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex items-center justify-end gap-2">
        {logHref && (
          <Button
            variant="link"
            size="xs"
            render={<a href={logHref} target="_blank" rel="noopener" />}
          >
            Open job log
          </Button>
        )}
        <Button
          variant="outline"
          size="xs"
          aria-label="Copy"
          onClick={() => copyToClipboard(own.map((l) => l.text).join("\n"))}
        >
          <Copy className="size-3" />
          Copy
        </Button>
      </div>
      {dropped > 0 && (
        <p className="text-xs text-muted-foreground">
          {dropped.toLocaleString()} earlier console lines are not loaded and may include lines of
          this job. Download the log from the console for the full output.
        </p>
      )}
      <Card
        variant="code"
        className="scrollbar-slim min-h-0 flex-1 overflow-auto whitespace-pre p-2 font-mono text-xs leading-5"
      >
        {own.length === 0 ? (
          <span className="text-muted-foreground">{loading ? "Loading log…" : emptyCopy}</span>
        ) : (
          own.map((l) => (
            <div key={l.n} className={l.error ? "text-destructive" : undefined}>
              {l.text}
            </div>
          ))
        )}
      </Card>
    </div>
  )
}

/** The inspect tier: one job's Summary, Data, Log and Command in a right sheet. */
export function JobSheet({
  run,
  job,
  jobs,
  open,
  tab,
  onTab,
  onClose,
  lines,
  dropped = 0,
  logLoading = false,
  now,
  live,
}: {
  run: RunResponse
  job: RunJob | null
  jobs: RunJob[]
  open: boolean
  tab: SheetTab
  onTab(tab: SheetTab): void
  onClose(): void
  lines: TaggedLine[]
  /** Console lines before the first of `lines`. */
  dropped?: number
  /** The console has not delivered its first lines yet. */
  logLoading?: boolean
  now: number
  live: boolean
}) {
  // Keeps the last job shown while the sheet animates out.
  const [lastJob, setLastJob] = useState(job)
  useEffect(() => {
    if (job) setLastJob(job)
  }, [job])
  const shown = job ?? lastJob
  if (!shown) return null

  const wildcards = formatWildcards(shown.wildcards)
  const wall = jobDuration(shown, now)
  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
    >
      <SheetContent className="gap-0 max-md:[&_a[data-slot=button]]:min-h-11 max-md:[&_button]:min-h-11 data-[side=right]:md:max-w-xl">
        <SheetHeader className="pr-12">
          <SheetTitle className="font-mono">{shown.rule}</SheetTitle>
          <SheetDescription className="flex flex-wrap items-center gap-x-2 gap-y-1">
            {wildcards && <span className="min-w-0 font-mono wrap-anywhere">{wildcards}</span>}
            <RunStatusBadge status={shown.status} />
            {wall !== null && <span className="tabular-nums">{formatSeconds(wall)}</span>}
            <span className="font-mono">#{shown.snakemake_job_id}</span>
          </SheetDescription>
        </SheetHeader>
        <Separator />
        <Tabs
          value={tab}
          onValueChange={(value) => onTab(value as SheetTab)}
          className="min-h-0 flex-1 gap-0"
        >
          <TabsList
            variant="line"
            className="mx-4 mt-3 shrink-0 max-md:group-data-horizontal/tabs:h-auto"
          >
            <TabsTrigger value="summary">Summary</TabsTrigger>
            <TabsTrigger value="data">Data</TabsTrigger>
            <TabsTrigger value="log">Log</TabsTrigger>
            <TabsTrigger value="command">Command</TabsTrigger>
          </TabsList>
          <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-4">
            <TabsContent value="summary">
              <Summary job={shown} now={now} />
            </TabsContent>
            <TabsContent value="data">
              <DataTab
                job={shown}
                jobs={jobs}
                run={run}
                live={live}
                active={open && tab === "data"}
              />
            </TabsContent>
            <TabsContent value="log" className="flex min-h-0 flex-1 flex-col">
              <LogTab run={run} job={shown} lines={lines} dropped={dropped} loading={logLoading} />
            </TabsContent>
            <TabsContent value="command">
              {shown.shellcmd ? (
                <Card variant="code" className="overflow-auto p-3 font-mono text-xs">
                  <pre className="whitespace-pre-wrap break-words">{shown.shellcmd}</pre>
                </Card>
              ) : (
                <p className="text-sm text-muted-foreground">No shell command recorded.</p>
              )}
            </TabsContent>
          </div>
        </Tabs>
      </SheetContent>
    </Sheet>
  )
}
