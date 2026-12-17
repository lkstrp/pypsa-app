/** The create/edit dialog for one schedule, with delete behind a confirm. */
import { useId, useState, type FormEvent, type ReactNode } from "react"
import { Term } from "@/components/Term"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { ApiError, type Schedule, type ScheduleIn } from "@/lib/api/client"
import { useCreateSchedule, useDeleteSchedule, useUpdateSchedule } from "@/lib/api/queries"
import { errorText } from "@/lib/format"
import { numberOrNull } from "@/lib/utils"

interface ScheduleDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The schedule being edited, or `null` for a new one. */
  schedule: Schedule | null
}

export function ScheduleDialog({ open, onOpenChange, schedule }: ScheduleDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{schedule ? "Edit schedule" : "Create schedule"}</DialogTitle>
          <DialogDescription>
            A batch of evals against dev, on a schedule. Leave a filter empty to run everything.
          </DialogDescription>
        </DialogHeader>
        {open && <ScheduleForm schedule={schedule} onOpenChange={onOpenChange} />}
      </DialogContent>
    </Dialog>
  )
}

function Field({ label, htmlFor, children }: { label: ReactNode; htmlFor?: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label className="text-sm font-medium" htmlFor={htmlFor}>
        {label}
      </label>
      {children}
    </div>
  )
}

function Check({ label, checked, onChange }: { label: ReactNode; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex items-center gap-1.5">
      <Checkbox checked={checked} onCheckedChange={onChange} />
      {label}
    </label>
  )
}

/** Empty text means unset. */
const orNull = (text: string) => text.trim() || null

function ScheduleForm({ schedule, onOpenChange }: { schedule: Schedule | null; onOpenChange: (open: boolean) => void }) {
  const create = useCreateSchedule()
  const update = useUpdateSchedule()
  const remove = useDeleteSchedule()
  const mutation = schedule ? update : create
  const cronErrorId = useId()

  const [name, setName] = useState(schedule?.name ?? "")
  const [cron, setCron] = useState(schedule?.schedule ?? "")
  const [kinds, setKinds] = useState(schedule?.kinds ?? "")
  const [tier, setTier] = useState(schedule?.tier ?? "")
  const [onlyNames, setOnlyNames] = useState(schedule?.only_names ?? "")
  const [trials, setTrials] = useState(schedule?.trials?.toString() ?? "")
  const [until, setUntil] = useState<ScheduleIn["until"]>(schedule?.until ?? "bundle")
  const [reuse, setReuse] = useState(schedule?.reuse ?? true)
  const [aa, setAa] = useState(schedule?.aa ?? false)
  const [tokenCap, setTokenCap] = useState(schedule?.token_cap?.toString() ?? "")
  const [eurCap, setEurCap] = useState(schedule?.eur_cap?.toString() ?? "")
  const [enabled, setEnabled] = useState(schedule?.enabled ?? false)
  const [confirming, setConfirming] = useState(false)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (!name.trim() || !cron.trim()) return
    const body: ScheduleIn = {
      name: name.trim(),
      schedule: cron.trim(),
      kinds: orNull(kinds),
      tier: orNull(tier),
      only_names: orNull(onlyNames),
      trials: numberOrNull(trials, (s) => Number.parseInt(s, 10)),
      until,
      reuse,
      aa,
      token_cap: numberOrNull(tokenCap, (s) => Number.parseInt(s, 10)),
      eur_cap: numberOrNull(eurCap, Number.parseFloat),
      enabled,
    }
    const done = { onSuccess: () => onOpenChange(false) }
    if (schedule) update.mutate({ id: schedule.id, body }, done)
    else create.mutate(body, done)
  }

  // A 422 is the API refusing the cron text, the only field it validates.
  const cronError = mutation.error instanceof ApiError && mutation.error.status === 422 ? mutation.error.message : null
  const otherError = (cronError ? null : mutation.error) ?? remove.error

  return (
    <form onSubmit={submit} className="flex flex-col gap-3">
      <Field label="Name" htmlFor="schedule-name">
        <Input id="schedule-name" value={name} onChange={(e) => setName(e.target.value)} />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Schedule (cron)" htmlFor="schedule-schedule">
          <Input
            id="schedule-schedule"
            required
            className="font-mono"
            placeholder="0 2 * * *"
            value={cron}
            aria-invalid={cronError ? true : undefined}
            aria-describedby={cronError ? cronErrorId : undefined}
            onChange={(e) => setCron(e.target.value)}
          />
          {cronError && (
            <p id={cronErrorId} className="text-xs text-destructive">
              {cronError}
            </p>
          )}
        </Field>
        <Field label={<Term term="tier">Tier</Term>} htmlFor="schedule-tier">
          <Input id="schedule-tier" placeholder="regression" value={tier} onChange={(e) => setTier(e.target.value)} />
        </Field>
      </div>
      <Field label="Kinds (comma-separated)" htmlFor="schedule-kinds">
        <Input id="schedule-kinds" value={kinds} onChange={(e) => setKinds(e.target.value)} />
      </Field>
      <Field label="Only names (comma-separated)" htmlFor="schedule-only">
        <Input id="schedule-only" value={onlyNames} onChange={(e) => setOnlyNames(e.target.value)} />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Trials (empty: k)" htmlFor="schedule-trials">
          <Input id="schedule-trials" type="number" min={1} value={trials} onChange={(e) => setTrials(e.target.value)} />
        </Field>
        <Field label={<Term term="stops at">Until</Term>} htmlFor="schedule-until">
          <select
            id="schedule-until"
            className="h-8 rounded-md border border-input bg-background px-2 text-sm"
            value={until}
            onChange={(e) => setUntil(e.target.value as ScheduleIn["until"])}
          >
            <option value="bundle">bundle</option>
            <option value="results">results</option>
          </select>
        </Field>
        <Field label={<Term term="caps">Token cap</Term>} htmlFor="schedule-token-cap">
          <Input
            id="schedule-token-cap"
            type="number"
            min={1}
            value={tokenCap}
            onChange={(e) => setTokenCap(e.target.value)}
          />
        </Field>
        <Field label={<Term term="caps">EUR cap</Term>} htmlFor="schedule-eur-cap">
          <Input
            id="schedule-eur-cap"
            type="number"
            min={0}
            step="any"
            value={eurCap}
            onChange={(e) => setEurCap(e.target.value)}
          />
        </Field>
      </div>
      <div className="flex gap-4 text-sm">
        <Check label={<Term term="reuse">Reuse</Term>} checked={reuse} onChange={setReuse} />
        <Check label={<Term term="A/A" />} checked={aa} onChange={setAa} />
        <Check label="Enabled" checked={enabled} onChange={setEnabled} />
      </div>
      {otherError && (
        <p role="alert" className="text-sm text-destructive">
          {errorText(otherError)}
        </p>
      )}
      <DialogFooter className="sm:justify-between">
        <div>
          {schedule && !confirming && (
            <Button type="button" variant="destructive" onClick={() => setConfirming(true)}>
              Delete
            </Button>
          )}
          {schedule && confirming && (
            <span className="flex items-center gap-2 text-sm">
              Delete this schedule?
              <Button
                type="button"
                variant="destructive"
                disabled={remove.isPending}
                onClick={() => remove.mutate(schedule.id, { onSuccess: () => onOpenChange(false) })}
              >
                Confirm delete
              </Button>
              <Button type="button" variant="outline" onClick={() => setConfirming(false)}>
                Keep
              </Button>
            </span>
          )}
        </div>
        <div className="flex gap-2">
          <Button variant="outline" type="button" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" disabled={!name.trim() || !cron.trim() || mutation.isPending}>
            Save
          </Button>
        </div>
      </DialogFooter>
    </form>
  )
}
