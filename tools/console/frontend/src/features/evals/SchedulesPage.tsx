/** Evals / Schedules: the list with create, edit, enable, run now, last batch and verdict. */
import { useState, type ReactNode } from "react"
import { Link } from "react-router"
import { Header } from "@/components/shell/Header"
import { PageHeader } from "@/components/shell/PageHeader"
import { GateBadge } from "@/components/GateBadge"
import { StateBadge } from "@/components/StateBadge"
import { Term } from "@/components/Term"
import { EmptyState, ErrorState, LoadingState } from "@/components/states"
import { Button } from "@/components/ui/button"
import { Switch } from "@/components/ui/switch"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import type { Schedule } from "@/lib/api/client"
import { useBatch, useRunSchedule, useSchedules, useSettings, useUpdateSchedule } from "@/lib/api/queries"
import { toScheduleIn } from "@/lib/api/queries/schedules"
import { errorText, formatEuro } from "@/lib/format"
import { batchHref } from "@/lib/segment"
import { ScheduleDialog } from "./ScheduleDialog"

/** The gate verdict of the schedule's last batch, read from that batch so its age does not matter. */
function Verdict({ batch }: { batch: string }) {
  const detail = useBatch(batch)
  if (!detail.data) {
    if (detail.isError) return <ErrorState error={detail.error} refetch={detail.refetch} />
    return null
  }
  const gate = detail.data.numbers?.gate
  if (!gate) return <span>—</span>
  return <GateBadge gate={gate} />
}

function ScheduleRow({
  schedule,
  defaultTrials,
  onEdit,
}: {
  schedule: Schedule
  defaultTrials: number | null
  onEdit: () => void
}) {
  const update = useUpdateSchedule()
  const run = useRunSchedule()
  const caps = [
    schedule.token_cap != null ? `${schedule.token_cap} tokens` : null,
    schedule.eur_cap != null ? formatEuro(schedule.eur_cap) : null,
  ].filter(Boolean)
  const error = update.error ?? run.error

  return (
    <TableRow data-testid={`schedule-${schedule.id}`}>
      <TableCell className="font-medium">{schedule.name}</TableCell>
      <TableCell className="font-mono">{schedule.schedule}</TableCell>
      <TableCell>
        {schedule.kinds ?? "all kinds"} / {schedule.tier ?? "all tiers"}
      </TableCell>
      <TableCell className="tabular-nums">{schedule.trials ?? defaultTrials ?? "–"}</TableCell>
      <TableCell>{schedule.until}</TableCell>
      <TableCell>{caps.length ? caps.join(" / ") : "—"}</TableCell>
      <TableCell>
        <Switch
          size="sm"
          aria-label="Enabled"
          checked={schedule.enabled}
          disabled={update.isPending}
          onCheckedChange={(enabled) =>
            update.mutate({ id: schedule.id, body: { ...toScheduleIn(schedule), enabled } })
          }
        />
      </TableCell>
      <TableCell>
        {schedule.last_batch ? (
          <div className="flex flex-wrap gap-x-2">
            <Link to={batchHref(schedule.last_batch)} className="font-mono underline underline-offset-2">
              {schedule.last_batch}
            </Link>
            {schedule.last_state && <StateBadge state={schedule.last_state} />}
            <Verdict batch={schedule.last_batch} />
          </div>
        ) : (
          "—"
        )}
        {run.data && (
          <div>
            Started{" "}
            <Link to={batchHref(run.data.batch)} className="font-mono underline underline-offset-2">
              {run.data.batch}
            </Link>
          </div>
        )}
        {error && (
          <p role="alert" className="text-destructive">
            {errorText(error)}
          </p>
        )}
      </TableCell>
      <TableCell>
        <div className="flex gap-2">
          <Button size="sm" variant="outline" onClick={() => run.mutate(schedule.id)} disabled={run.isPending}>
            Run now
          </Button>
          <Button size="sm" variant="outline" onClick={onEdit}>
            Edit
          </Button>
        </div>
      </TableCell>
    </TableRow>
  )
}

export function SchedulesPage() {
  const schedules = useSchedules()
  const settings = useSettings()
  // A schedule without its own trial count runs k trials from settings, else 1.
  const defaultTrials = settings.data ? (settings.data.k ?? 1) : null
  const [editing, setEditing] = useState<Schedule | "new" | null>(null)

  let body: ReactNode
  if (schedules.isPending) body = <LoadingState />
  else if (!schedules.data) body = <ErrorState error={schedules.error} refetch={schedules.refetch} />
  else if (schedules.data.length === 0) body = <EmptyState>No schedules yet.</EmptyState>
  else {
    body = (
      <div className="overflow-x-auto">
        {/* Without this a failed request reads as an empty trial count. */}
        {settings.isError && <ErrorState error={settings.error} refetch={settings.refetch} />}
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Name</TableHead>
              <TableHead>Cron</TableHead>
              <TableHead>
                Kinds / <Term term="tier">tier</Term>
              </TableHead>
              <TableHead>Trials</TableHead>
              <TableHead>
                <Term term="stops at">Stops at</Term>
              </TableHead>
              <TableHead>
                <Term term="caps">Caps</Term>
              </TableHead>
              <TableHead>Enabled</TableHead>
              <TableHead>Last batch</TableHead>
              <TableHead />
            </TableRow>
          </TableHeader>
          <TableBody>
            {schedules.data.map((s) => (
              <ScheduleRow
                key={s.id}
                schedule={s}
                defaultTrials={defaultTrials}
                onEdit={() => setEditing(s)}
              />
            ))}
          </TableBody>
        </Table>
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col">
      <Header />
      <PageHeader>
        <Button size="sm" onClick={() => setEditing("new")}>
          Create schedule
        </Button>
      </PageHeader>
      <main className="min-h-0 flex-1 overflow-auto p-4">{body}</main>
      {editing && (
        <ScheduleDialog open onOpenChange={() => setEditing(null)} schedule={editing === "new" ? null : editing} />
      )}
    </div>
  )
}
