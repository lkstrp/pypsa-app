/** The create/edit dialog for one schedule. */
import { useState, type FormEvent } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { ApiError, type Schedule, type ScheduleIn } from "@/lib/api/client"
import { useCreateSchedule, useUpdateSchedule } from "@/lib/api/queries"
import { numberOrNull } from "@/lib/utils"

interface ScheduleDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The schedule being edited, or `null` for a new one. */
  schedule: Schedule | null
}

const UNTIL_ITEMS = [
  { value: "bundle", label: "bundle" },
  { value: "results", label: "results" },
]

export function ScheduleDialog({ open, onOpenChange, schedule }: ScheduleDialogProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{schedule ? "Edit schedule" : "New schedule"}</DialogTitle>
          <DialogDescription>
            A batch of evals against dev, on a schedule. Leave a filter empty to run everything.
          </DialogDescription>
        </DialogHeader>
        {open && <ScheduleForm schedule={schedule} onOpenChange={onOpenChange} />}
      </DialogContent>
    </Dialog>
  )
}

function Field({ label, htmlFor, children }: { label: string; htmlFor?: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label className="text-sm font-medium" htmlFor={htmlFor}>
        {label}
      </label>
      {children}
    </div>
  )
}

/** Empty text means unset. */
const orNull = (text: string) => text.trim() || null

function ScheduleForm({ schedule, onOpenChange }: { schedule: Schedule | null; onOpenChange: (open: boolean) => void }) {
  const create = useCreateSchedule()
  const update = useUpdateSchedule()
  const mutation = schedule ? update : create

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

  return (
    <form onSubmit={submit} className="flex flex-col gap-3">
      <Field label="Name" htmlFor="schedule-name">
        <Input id="schedule-name" value={name} onChange={(e) => setName(e.target.value)} />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Schedule (cron)" htmlFor="schedule-schedule">
          <Input
            id="schedule-schedule"
            className="font-mono"
            placeholder="0 2 * * *"
            value={cron}
            onChange={(e) => setCron(e.target.value)}
          />
        </Field>
        <Field label="Tier" htmlFor="schedule-tier">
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
          <Input
            id="schedule-trials"
            type="number"
            min={1}
            value={trials}
            onChange={(e) => setTrials(e.target.value)}
          />
        </Field>
        <Field label="Until">
          <Select value={until} onValueChange={(v) => v && setUntil(v as ScheduleIn["until"])} items={UNTIL_ITEMS}>
            <SelectTrigger aria-label="Until" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {UNTIL_ITEMS.map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <Field label="Token cap" htmlFor="schedule-token-cap">
          <Input
            id="schedule-token-cap"
            type="number"
            min={1}
            value={tokenCap}
            onChange={(e) => setTokenCap(e.target.value)}
          />
        </Field>
        <Field label="EUR cap" htmlFor="schedule-eur-cap">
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
        <label className="flex items-center gap-1.5">
          <input type="checkbox" checked={reuse} onChange={(e) => setReuse(e.target.checked)} />
          Reuse
        </label>
        <label className="flex items-center gap-1.5">
          <input type="checkbox" checked={aa} onChange={(e) => setAa(e.target.checked)} />
          A/A
        </label>
        <label className="flex items-center gap-1.5">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          Enabled
        </label>
      </div>
      {mutation.error && (
        <p role="alert" className="text-sm text-destructive">
          {mutation.error instanceof ApiError ? mutation.error.message : "Something went wrong."}
        </p>
      )}
      <DialogFooter>
        <DialogClose render={<Button variant="outline" type="button" />}>Cancel</DialogClose>
        <Button type="submit" disabled={!name.trim() || !cron.trim() || mutation.isPending}>
          {mutation.isPending && <Loader2 className="animate-spin" />}
          Save
        </Button>
      </DialogFooter>
    </form>
  )
}
