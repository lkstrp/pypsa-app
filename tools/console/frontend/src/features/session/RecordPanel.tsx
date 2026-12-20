/** The session page's right rail, the stored record and the review label form. */
import { useState } from "react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { buttonVariants } from "@/components/ui/button-variants"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import { OutcomeChip } from "@/components/OutcomeChip"
import { StageBar } from "@/components/StageBar"
import { useFailureModes, useSaveLabel, type SessionDetail } from "@/lib/api/queries"
import { errorText, formatEuro, formatPercent } from "@/lib/format"
import { cn } from "@/lib/utils"

const OUTCOMES = [
  { value: "finished", label: "Finished" },
  { value: "abandoned", label: "Abandoned" },
  { value: "errored", label: "Errored" },
]

function offeredKind(kind: string): string {
  return OUTCOMES.some((item) => item.value === kind) ? kind : ""
}

function formatDurationS(seconds: number): string {
  if (seconds < 90) return `${Math.round(seconds)} s`
  const minutes = Math.round(seconds / 60)
  return minutes < 90 ? `${minutes} min` : `${(minutes / 60).toFixed(1)} h`
}

function formatTokens(n: number): string {
  return n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n)
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section aria-label={title} className="flex flex-col gap-1.5">
      <h3 className="text-sm font-medium">{title}</h3>
      {children}
    </section>
  )
}

function KeyValues({ rows }: { rows: [string, React.ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1 text-xs">
      {rows.map(([key, value]) => (
        <div key={key} className="contents">
          <dt className="text-muted-foreground">{key}</dt>
          <dd className="min-w-0">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function LabelForm({ detail }: { detail: SessionDetail }) {
  const sessionId = detail.row.id
  const label = detail.label
  const { data: modes } = useFailureModes()
  const save = useSaveLabel(sessionId)
  const [outcome, setOutcome] = useState<string>(label?.outcome ?? offeredKind(detail.row.outcome.kind))
  const [confirmed, setConfirmed] = useState(label?.outcome_confirmed ?? true)
  // Only the derived outcome can be confirmed, a picked one corrects it.
  const corrected = outcome !== detail.row.outcome.kind
  const [picked, setPicked] = useState<string[]>(label?.failure_modes ?? [])
  const [note, setNote] = useState(label?.note ?? "")
  const [newMode, setNewMode] = useState("")
  // Picked modes the store does not know yet are offered too.
  const offered = [...(modes ?? []), ...picked.filter((mode) => !modes?.includes(mode))]

  const toggle = (mode: string) =>
    setPicked((current) => (current.includes(mode) ? current.filter((m) => m !== mode) : [...current, mode]))
  const addMode = () => {
    const mode = newMode.trim()
    if (mode) setPicked((current) => (current.includes(mode) ? current : [...current, mode]))
    setNewMode("")
  }

  return (
    <form
      className="flex flex-col gap-2 text-xs"
      onSubmit={(event) => {
        event.preventDefault()
        save.mutate({ outcome, outcome_confirmed: confirmed && !corrected, failure_modes: picked, note })
      }}
    >
      <div className="flex items-center gap-2">
        <span className="text-muted-foreground">outcome</span>
        <Select value={outcome} onValueChange={(v) => v && setOutcome(v)} items={OUTCOMES}>
          <SelectTrigger aria-label="Outcome" size="sm">
            <SelectValue placeholder="Pick an outcome" />
          </SelectTrigger>
          <SelectContent>
            {OUTCOMES.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <label className="flex items-center gap-2">
        <Checkbox
          checked={confirmed && !corrected}
          disabled={corrected}
          onCheckedChange={(v) => setConfirmed(v === true)}
          aria-label="Outcome confirmed"
        />
        Outcome confirmed
      </label>
      <div className="flex flex-wrap gap-1.5" role="group" aria-label="Failure modes">
        {offered.map((mode) => {
          const on = picked.includes(mode)
          return (
            <button
              key={mode}
              type="button"
              aria-pressed={on}
              onClick={() => toggle(mode)}
              className="rounded-[6px] focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
            >
              <Badge variant={on ? "destructive" : "outline"}>{mode}</Badge>
            </button>
          )
        })}
      </div>
      <Input
        aria-label="New failure mode"
        placeholder="Add a failure mode"
        value={newMode}
        onChange={(e) => setNewMode(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Enter") return
          e.preventDefault()
          addMode()
        }}
        onBlur={addMode}
        className="h-7 text-xs"
      />
      <Textarea rows={2} aria-label="Note" placeholder="Note" value={note} onChange={(e) => setNote(e.target.value)} />
      <div className="flex items-center gap-2">
        <Button type="submit" size="sm" disabled={save.isPending || !outcome}>
          Save label
        </Button>
        {save.isSuccess && <span className="text-success">Saved</span>}
        {save.isError && <span className="text-destructive">{errorText(save.error)}</span>}
      </div>
    </form>
  )
}

function LabelSummary({ label }: { label: NonNullable<SessionDetail["label"]> }) {
  return (
    <div className="flex flex-col gap-1 text-xs">
      <span>
        <span className="text-muted-foreground">labelled outcome </span>
        {label.outcome}
        {label.outcome_confirmed ? " (confirmed)" : ""}
      </span>
      {label.failure_modes.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {label.failure_modes.map((mode) => (
            <Badge key={mode} variant="destructive">
              {mode}
            </Badge>
          ))}
        </div>
      )}
      {label.note && <p className="whitespace-pre-wrap">{label.note}</p>}
    </div>
  )
}

export function RecordPanel({ detail }: { detail: SessionDetail }) {
  const { record, row } = detail
  return (
    <aside
      aria-label="Record"
      className="flex max-h-72 w-full shrink-0 flex-col gap-4 overflow-auto border-t border-border p-3 md:max-h-none md:w-72 md:border-t-0 md:border-l"
    >
      <Section title="Record">
        <KeyValues
          rows={[
            ["stage reached", <StageBar key="s" stage={record.stage} />],
            [
              "turns",
              `${record.turns} · ${record.model_calls} model calls · ${record.tool_calls} tool calls · ${record.tool_errors} errors`,
            ],
            [
              "tokens",
              `${formatTokens(record.input_tokens)} in · ${formatTokens(record.output_tokens)} out` +
                (record.cache_hit_rate != null ? ` · ${formatPercent(record.cache_hit_rate)} cached` : ""),
            ],
            ["cost", formatEuro(record.cost_eur)],
            ["duration", formatDurationS(record.duration_s)],
            ...(record.tile ? ([["tile", record.tile]] as [string, string][]) : []),
            ["regenerates", String(record.regenerates)],
            ...(record.answers.length
              ? ([
                  [
                    "answers",
                    record.answers
                      .map((a) => `${a.key}: ${[...a.values, a.other].filter(Boolean).join(", ")}`)
                      .join("; "),
                  ],
                ] as [string, string][])
              : []),
            ...(record.reports.length ? ([["reports", record.reports.join(", ")]] as [string, string][]) : []),
          ]}
        />
      </Section>
      <Section title="Signals">
        {record.signals.length === 0 ? (
          <span className="text-xs text-muted-foreground">none</span>
        ) : (
          <div className="flex flex-wrap gap-1.5">
            {record.signals.map((signal) => (
              <Badge key={signal.kind} variant="warning">
                {signal.kind} {signal.count}
              </Badge>
            ))}
          </div>
        )}
      </Section>
      {record.eval && (
        <Section title="Eval">
          <div className="flex flex-col gap-1 text-xs">
            <span>
              {record.eval.case} · {record.eval.batch}
            </span>
            <Badge variant={record.eval.passed ? "success" : record.eval.passed === false ? "destructive" : "muted"}>
              {record.eval.passed === null ? "no verdict" : record.eval.passed ? "passed" : "failed"}
            </Badge>
            {(record.eval.expectations ?? []).length > 0 && (
              <ul aria-label="Expectations" className="flex flex-col gap-0.5">
                {(record.eval.expectations ?? []).map((e) => (
                  <li key={e.name} className={cn(e.result === "fail" && "text-destructive")}>
                    <span className="font-mono">{e.name}</span> {e.result}: expected {e.expected}, observed {e.observed}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </Section>
      )}
      <Section title="Review">
        <div className="flex items-center gap-2 text-xs">
          <span className="text-muted-foreground">outcome</span>
          <OutcomeChip outcome={row.outcome} />
        </div>
        {detail.in_queue ? (
          <LabelForm key={row.id} detail={detail} />
        ) : (
          detail.label && <LabelSummary label={detail.label} />
        )}
        <a
          href={`/api/sessions/${encodeURIComponent(row.id)}/persona-draft`}
          download={`${row.id}-persona.yaml`}
          className={cn(buttonVariants({ variant: "outline", size: "sm" }), "w-fit")}
        >
          Export as case draft
        </a>
      </Section>
    </aside>
  )
}
