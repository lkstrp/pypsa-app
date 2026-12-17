/** Evals / Batches: the newest batches with their per-tier numbers, and the run-a-batch action. */
import { useState, type ReactNode } from "react"
import { Link, useNavigate } from "react-router"
import { Header } from "@/components/shell/Header"
import { PageHeader } from "@/components/shell/PageHeader"
import { BatchProgress } from "@/components/BatchProgress"
import { StateBadge } from "@/components/StateBadge"
import { Term } from "@/components/Term"
import { EmptyState, ErrorState, LoadingState } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { batchHref } from "@/lib/segment"
import { useBatches, useRunSchedule, useSchedules } from "@/lib/api/queries"
import {
  errorText,
  formatEuro,
  formatInterval,
  formatPercent,
  formatPoints,
  formatTimestamp,
  shortCommit,
} from "@/lib/format"

type BatchRow = NonNullable<ReturnType<typeof useBatches>["data"]>[number]


const isQueuedOrRunning = (b: BatchRow) => b.state === "queued" || b.state === "running"

/** Tier names across the rows, in first-seen order. */
function tierNames(rows: BatchRow[]): string[] {
  const names: string[] = []
  for (const row of rows) {
    for (const t of row.numbers?.tiers ?? []) if (!names.includes(t.tier)) names.push(t.tier)
  }
  return names
}

function TierCell({ row, tier }: { row: BatchRow; tier: string }) {
  const numbers = row.numbers?.tiers.find((t) => t.tier === tier)
  const delta = row.change?.tiers.find((t) => t.tier === tier)
  if (!numbers) return <TableCell className="text-muted-foreground">–</TableCell>
  return (
    <TableCell className="tabular-nums">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span>{formatPercent(numbers.pass_rate)}</span>
        <span className="text-muted-foreground">{formatInterval(numbers.interval)}</span>
      </div>
      <div className="flex flex-wrap gap-x-2 text-muted-foreground">
        <span>{formatPercent(numbers.pass_k)}</span>
        <span>{delta ? formatPoints(delta.diff) : "–"}</span>
      </div>
    </TableCell>
  )
}

function uncountedTotal(row: BatchRow): number | null {
  if (!row.numbers) return null
  let total = 0
  for (const t of row.numbers.tiers) for (const n of Object.values(t.uncounted)) total += n
  return total
}

function BatchTableRow({ row, tiers }: { row: BatchRow; tiers: string[] }) {
  const uncounted = uncountedTotal(row)
  return (
    <TableRow data-testid={`batch-${row.batch}`}>
      <TableCell>
        <div className="flex items-center gap-2">
          <Link to={batchHref(row.batch)} className="font-mono underline underline-offset-2">
            {row.batch}
          </Link>
          {row.aa && (
            <Badge variant="outline">
              <Term term="A/A" />
            </Badge>
          )}
        </div>
      </TableCell>
      <TableCell>
        <div>{row.schedule_name ?? "–"}</div>
        <div className="text-muted-foreground">{row.trigger}</div>
      </TableCell>
      <TableCell className="font-mono">{shortCommit(row.app_commit)}</TableCell>
      {tiers.map((t) => (
        <TierCell key={t} row={row} tier={t} />
      ))}
      <TableCell className="tabular-nums">{uncounted ?? "–"}</TableCell>
      <TableCell className="tabular-nums">{formatEuro(row.numbers?.spend.cost_eur)}</TableCell>
      <TableCell>
        <div className="flex items-center gap-2">
          <StateBadge state={row.state} />
          {isQueuedOrRunning(row) && <BatchProgress progress={row.progress} />}
        </div>
      </TableCell>
      <TableCell className="whitespace-nowrap">
        {formatTimestamp(row.finished_at ?? row.started_at ?? row.queued_at)}
      </TableCell>
    </TableRow>
  )
}

function BatchTable({ rows }: { rows: BatchRow[] }) {
  const tiers = tierNames(rows)
  return (
    <div className="overflow-x-auto">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Batch</TableHead>
            <TableHead>Schedule</TableHead>
            <TableHead>Commit</TableHead>
            {tiers.map((t) => (
              <TableHead key={t}>
                <div>{t}</div>
                <div className="text-xs font-normal">
                  Pass rate / <Term term="interval">Interval</Term> / <Term term="pass^k" /> / Change
                </div>
              </TableHead>
            ))}
            <TableHead>Not counted</TableHead>
            <TableHead>Cost</TableHead>
            <TableHead>State</TableHead>
            <TableHead>Date</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => (
            <BatchTableRow key={row.batch} row={row} tiers={tiers} />
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

function RunBatchDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const navigate = useNavigate()
  const schedules = useSchedules()
  const run = useRunSchedule()
  const [chosen, setChosen] = useState<string>("")
  const list = schedules.data ?? []
  const selected = chosen || (list[0] ? String(list[0].id) : "")

  let body: ReactNode
  if (schedules.isPending) body = <LoadingState />
  else if (schedules.error) body = <ErrorState error={schedules.error} refetch={schedules.refetch} />
  else if (list.length === 0) {
    body = (
      <p className="text-sm">
        There is no schedule to run.{" "}
        <Link to="/evals/schedules" className="underline underline-offset-2">
          Create one on Schedules
        </Link>
      </p>
    )
  } else {
    body = (
      <label className="flex flex-col gap-1 text-sm">
        Schedule
        <select
          className="h-8 rounded-md border border-input bg-background px-2"
          value={selected}
          onChange={(e) => setChosen(e.target.value)}
        >
          {list.map((s) => (
            <option key={s.id} value={String(s.id)}>
              {s.name}
            </option>
          ))}
        </select>
      </label>
    )
  }

  const submit = () => run.mutate(Number(selected), { onSuccess: (batch) => void navigate(batchHref(batch.batch)) })

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Run a batch</DialogTitle>
          <DialogDescription>Queues a batch of the chosen schedule now, whatever its timing.</DialogDescription>
        </DialogHeader>
        {body}
        {run.error && (
          <p role="alert" className="text-sm text-destructive">
            {errorText(run.error)}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={submit} disabled={!selected || run.isPending}>
            Run
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function BatchesPage() {
  const { data, error, refetch, isPending } = useBatches(100)
  const [dialogOpen, setDialogOpen] = useState(false)

  let body: ReactNode
  if (isPending) body = <LoadingState />
  else if (!data) body = <ErrorState error={error} refetch={refetch} />
  else if (data.length === 0) body = <EmptyState>No batches yet.</EmptyState>
  else body = <BatchTable rows={data} />

  return (
    <div className="flex h-full flex-col">
      <Header />
      <PageHeader>
        <Button size="sm" onClick={() => setDialogOpen(true)}>
          Run a batch
        </Button>
      </PageHeader>
      <main className="min-h-0 flex-1 overflow-auto p-4">{body}</main>
      {dialogOpen && <RunBatchDialog open onOpenChange={setDialogOpen} />}
    </div>
  )
}
