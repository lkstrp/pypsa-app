/** The Schedules page, schedule table, batch queue and settings. */
import { Fragment, useState } from "react"
import { Link } from "react-router"
import { ChevronDown, ChevronRight, Pencil, Play, Plus, Trash2 } from "lucide-react"
import { Header } from "@/components/shell/Header"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Switch } from "@/components/ui/switch"
import type { BatchRow, Schedule } from "@/lib/api/client"
import { errorText, formatTimestamp } from "@/lib/format"
import {
  useBatches,
  useCancelBatch,
  useDeleteSchedule,
  toScheduleIn,
  useRunSchedule,
  useSettings,
  useSchedules,
  useUpdateSchedule,
} from "@/lib/api/queries"
import { SettingsPanel } from "./SettingsPanel"
import { ScheduleDialog } from "./ScheduleDialog"

type BadgeVariant = "default" | "secondary" | "destructive" | "outline"

const STATE_VARIANT: Record<string, BadgeVariant> = {
  queued: "secondary",
  running: "default",
  finished: "outline",
  failed: "destructive",
  cancelled: "secondary",
  skipped: "secondary",
}

function StateBadge({ state }: { state: string | null }) {
  if (!state) return <span className="text-muted-foreground">–</span>
  return <Badge variant={STATE_VARIANT[state] ?? "outline"}>{state}</Badge>
}

function filterSummary(schedule: Schedule): string {
  const parts = [
    schedule.tier && `tier ${schedule.tier}`,
    schedule.kinds && `kinds ${schedule.kinds}`,
    schedule.only_names && `only ${schedule.only_names}`,
  ].filter(Boolean)
  return parts.length > 0 ? parts.join(", ") : "all"
}

function capsSummary(schedule: Schedule): string {
  const parts = [
    schedule.token_cap != null && `${schedule.token_cap.toLocaleString("en")} tok`,
    schedule.eur_cap != null && `€${schedule.eur_cap}`,
  ].filter(Boolean)
  return parts.length > 0 ? parts.join(" / ") : "–"
}

export function SchedulesPage() {
  const { data: schedules, error } = useSchedules()
  const [dialog, setDialog] = useState<{ open: boolean; schedule: Schedule | null }>({ open: false, schedule: null })
  const { data: settings } = useSettings()
  const update = useUpdateSchedule()
  const run = useRunSchedule()
  const remove = useDeleteSchedule()

  const actionError = update.error ?? run.error ?? remove.error

  return (
    <div className="flex h-full flex-col">
      <Header breadcrumb="Schedules">
        <Button size="sm" onClick={() => setDialog({ open: true, schedule: null })}>
          <Plus className="size-4" />
          New schedule
        </Button>
      </Header>
      <div className="flex-1 overflow-auto">
        {actionError && (
          <p role="alert" className="px-3 pt-2 text-sm text-destructive">
            {errorText(actionError)}
          </p>
        )}
        <section aria-label="Schedules">
          {!schedules ? (
            <p className="p-4 text-sm text-muted-foreground">{error ? errorText(error) : "Loading schedules…"}</p>
          ) : schedules.length === 0 ? (
            <p className="p-4 text-sm text-muted-foreground">No schedules yet.</p>
          ) : (
            <table className="w-full text-sm whitespace-nowrap">
              <thead className="bg-canvas text-xs text-muted-foreground">
                <tr className="border-b border-border">
                  <th className="px-3 py-2 text-left font-medium">Name</th>
                  <th className="px-3 py-2 text-left font-medium">Schedule</th>
                  <th className="px-3 py-2 text-left font-medium">Filter</th>
                  <th className="px-3 py-2 text-right font-medium">Trials</th>
                  <th className="px-3 py-2 text-left font-medium">Caps</th>
                  <th className="px-3 py-2 text-left font-medium">Enabled</th>
                  <th className="px-3 py-2 text-left font-medium">Last batch</th>
                  <th className="px-3 py-2 text-left font-medium">Last state</th>
                  <th className="px-3 py-2 text-right font-medium">Actions</th>
                </tr>
              </thead>
              <tbody>
                {schedules.map((schedule) => (
                  <tr key={schedule.id} className="border-b border-border last:border-0">
                    <td className="px-3 py-2">{schedule.name}</td>
                    <td className="px-3 py-2 font-mono text-xs">
                      {schedule.schedule}
                    </td>
                    <td className="px-3 py-2">{filterSummary(schedule)}</td>
                    <td className="px-3 py-2 text-right">
                      {schedule.trials ?? (
                        <span className="text-muted-foreground">
                          {settings?.k != null ? `k (${settings.k})` : "1 (k unset)"}
                        </span>
                      )}
                    </td>
                    <td className="px-3 py-2 font-mono text-xs">{capsSummary(schedule)}</td>
                    <td className="px-3 py-2">
                      <Switch
                        aria-label={`Enable ${schedule.name}`}
                        checked={schedule.enabled}
                        disabled={update.isPending}
                        onCheckedChange={(enabled) =>
                          update.mutate({ id: schedule.id, body: { ...toScheduleIn(schedule), enabled } })
                        }
                      />
                    </td>
                    <td className="px-3 py-2 font-mono text-xs">{schedule.last_batch ?? "–"}</td>
                    <td className="px-3 py-2">
                      <StateBadge state={schedule.last_state ?? null} />
                    </td>
                    <td className="px-3 py-2 text-right">
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Edit ${schedule.name}`}
                        onClick={() => setDialog({ open: true, schedule })}
                      >
                        <Pencil />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Run ${schedule.name} now`}
                        disabled={run.isPending}
                        onClick={() => run.mutate(schedule.id)}
                      >
                        <Play />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`Delete ${schedule.name}`}
                        disabled={remove.isPending}
                        onClick={() => {
                          if (window.confirm(`Delete schedule "${schedule.name}"?`)) remove.mutate(schedule.id)
                        }}
                      >
                        <Trash2 />
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
        <h2 className="px-3 pt-4 pb-1 text-sm font-medium">Batches</h2>
        <BatchesTable schedules={schedules ?? []} />
        <h2 className="px-3 pt-4 text-sm font-medium">Settings</h2>
        <SettingsPanel />
      </div>
      <ScheduleDialog
        open={dialog.open}
        onOpenChange={(open) => setDialog((prev) => ({ ...prev, open }))}
        schedule={dialog.schedule}
      />
    </div>
  )
}

const ACTIVE_STATES: BatchRow["state"][] = ["queued", "running"]

function BatchesTable({ schedules }: { schedules: Schedule[] }) {
  const { data: batches, error } = useBatches()
  const cancel = useCancelBatch()
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const names = new Map(schedules.map((t) => [t.id, t.name]))

  const toggle = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  if (!batches) {
    return <p className="p-4 text-sm text-muted-foreground">{error ? errorText(error) : "Loading batches…"}</p>
  }
  if (batches.length === 0) return <p className="px-3 py-2 text-sm text-muted-foreground">No batches yet.</p>

  return (
    <section aria-label="Batches">
      {cancel.error && (
        <p role="alert" className="px-3 text-sm text-destructive">
          {errorText(cancel.error)}
        </p>
      )}
      <table className="w-full text-sm whitespace-nowrap">
        <thead className="bg-canvas text-xs text-muted-foreground">
          <tr className="border-b border-border">
            <th className="px-3 py-2 text-left font-medium">Batch</th>
            <th className="px-3 py-2 text-left font-medium">Schedule</th>
            <th className="px-3 py-2 text-left font-medium">State</th>
            <th className="px-3 py-2 text-left font-medium">Reason</th>
            <th className="px-3 py-2 text-right font-medium">Exit code</th>
            <th className="px-3 py-2 text-left font-medium">Started</th>
            <th className="px-3 py-2 text-right font-medium">Actions</th>
          </tr>
        </thead>
        <tbody>
          {batches.map((batch) => {
            const open = expanded.has(batch.batch)
            return (
              <Fragment key={batch.batch}>
                <tr className="border-b border-border last:border-0">
                  <td className="px-3 py-2 font-mono text-xs">
                    <Link to={`/batches/${batch.batch}`} className="underline underline-offset-2 hover:text-foreground relative after:absolute after:-inset-x-1 after:-inset-y-3 after:content-[''] sm:after:hidden">
                      {batch.batch}
                    </Link>
                  </td>
                  <td className="px-3 py-2">
                    {batch.schedule_id !== null ? (names.get(batch.schedule_id) ?? `#${batch.schedule_id}`) : "–"}
                  </td>
                  <td className="px-3 py-2">
                    <StateBadge state={batch.state} />
                    {batch.aa && (
                      <Badge variant="outline" className="ml-1">
                        A/A
                      </Badge>
                    )}
                  </td>
                  <td className="px-3 py-2">{batch.reason ?? "–"}</td>
                  <td className="px-3 py-2 text-right font-mono text-xs">{batch.exit_code ?? "–"}</td>
                  <td className="px-3 py-2 text-muted-foreground">{formatTimestamp(batch.started_at)}</td>
                  <td className="px-3 py-2 text-right">
                    {batch.stderr_tail && (
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={`${open ? "Hide" : "Show"} stderr of ${batch.batch}`}
                        aria-expanded={open}
                        onClick={() => toggle(batch.batch)}
                      >
                        {open ? <ChevronDown /> : <ChevronRight />}
                      </Button>
                    )}
                    {ACTIVE_STATES.includes(batch.state) && (
                      <Button
                        variant="outline"
                        size="xs"
                        aria-label={`Cancel batch ${batch.batch}`}
                        disabled={cancel.isPending}
                        onClick={() => cancel.mutate(batch.batch)}
                      >
                        Cancel
                      </Button>
                    )}
                  </td>
                </tr>
                {open && batch.stderr_tail && (
                  <tr className="border-b border-border">
                    <td colSpan={7} className="px-3 py-2">
                      <pre className="max-h-64 overflow-auto rounded bg-muted p-2 font-mono text-xs whitespace-pre-wrap">
                        {batch.stderr_tail}
                      </pre>
                    </td>
                  </tr>
                )}
              </Fragment>
            )
          })}
        </tbody>
      </table>
    </section>
  )
}
