/**
 * The Settings page: the gate, token prices and retention under one Save, and a
 * read-only card of what the console is connected to.
 */
import { useState, type FormEvent, type ReactNode } from "react"
import { Link } from "react-router"
import { Header } from "@/components/shell/Header"
import { PageHeader } from "@/components/shell/PageHeader"
import { Term } from "@/components/Term"
import { ErrorState, LoadingState } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import type { Connections, ModelPrice } from "@/lib/api/client"
import { useConnections, useSaveSettings, useSettings } from "@/lib/api/queries"
import { errorText, formatPercent, formatPoints, formatTimestamp } from "@/lib/format"
import { numberOrNull } from "@/lib/utils"

type SettingsData = NonNullable<ReturnType<typeof useSettings>["data"]>
type LastAA = NonNullable<SettingsData["last_aa"]>

const FORM_ID = "settings-form"

const PRICE_FIELDS = [
  ["input", "Input"],
  ["output", "Output"],
  ["cache_read", "Cache read"],
  ["cache_write", "Cache write"],
] as const

type Rates = Record<(typeof PRICE_FIELDS)[number][0], string>

const ROLE_LABELS: Record<string, string> = { sim: "Sim", judge: "Judge", session: "Sessions" }

function roleLabel(roles: string[] | undefined): string {
  const names = (roles ?? []).map((role) => ROLE_LABELS[role] ?? role)
  return names.length > 1 ? `${names[0]} and ${names.slice(1).join(" and ").toLowerCase()}` : (names[0] ?? "")
}

/** The parsed rates of one row: null when every cell is empty (no rate
 *  set), undefined while only some are filled or a cell is unparsable. */
function parseRates(rates: Rates): ModelPrice | null | undefined {
  if (PRICE_FIELDS.every(([field]) => rates[field].trim() === "")) return null
  const parsed = PRICE_FIELDS.map(([field]) => [field, rates[field].trim() === "" ? Number.NaN : Number(rates[field])] as const)
  if (parsed.some(([, value]) => Number.isNaN(value))) return undefined
  return Object.fromEntries(parsed) as ModelPrice
}

export function SettingsPage() {
  const { data, error, isError, refetch } = useSettings()
  const save = useSaveSettings()

  return (
    <div className="flex h-full flex-col">
      <Header />
      <PageHeader title="Settings">
        {data && (
          <Button type="submit" form={FORM_ID} size="sm" disabled={save.isPending}>
            Save settings
          </Button>
        )}
      </PageHeader>
      <main className="min-h-0 flex-1 overflow-auto p-4">
        <div className="flex max-w-4xl flex-col gap-4">
          {data ? (
            <SettingsForm settings={data} save={save} />
          ) : isError ? (
            <ErrorState error={error} refetch={refetch} />
          ) : (
            <LoadingState label="Loading settings…" />
          )}
          <ConnectionsCard />
        </div>
      </main>
    </div>
  )
}

function SettingsForm({ settings, save }: { settings: SettingsData; save: ReturnType<typeof useSaveSettings> }) {
  const [k, setK] = useState(settings.k?.toString() ?? "")
  const [threshold, setThreshold] = useState(settings.threshold?.toString() ?? "")
  const [retention, setRetention] = useState(settings.retention_days?.toString() ?? "")
  const [idle, setIdle] = useState(settings.idle_hours.toString())
  const [cells, setCells] = useState<Record<string, Rates>>(() =>
    Object.fromEntries(
      Object.entries(settings.prices ?? {}).map(([model, price]) => [
        model,
        Object.fromEntries(PRICE_FIELDS.map(([field]) => [field, price ? String(price[field]) : ""])) as Rates,
      ]),
    ),
  )
  const [attempted, setAttempted] = useState(false)

  const setCell = (model: string, field: keyof ModelPrice, text: string) =>
    setCells((prev) => ({ ...prev, [model]: { ...prev[model], [field]: text } }))

  const parsed = Object.fromEntries(Object.entries(cells).map(([model, rates]) => [model, parseRates(rates)]))
  const incomplete = Object.values(parsed).some((price) => price === undefined)
  const idleHours = numberOrNull(idle, Number)
  const idleInvalid = idleHours === null || !Number.isInteger(idleHours) || idleHours < 1

  const submit = (e: FormEvent) => {
    e.preventDefault()
    setAttempted(true)
    if (incomplete || idleHours === null || idleInvalid) return
    save.mutate({
      k: numberOrNull(k, (s) => Number.parseInt(s, 10)),
      threshold: numberOrNull(threshold, Number.parseFloat),
      retention_days: numberOrNull(retention, (s) => Number.parseInt(s, 10)),
      idle_hours: idleHours,
      prices: parsed as Record<string, ModelPrice | null>,
    })
  }

  return (
    <form id={FORM_ID} onSubmit={submit} className="flex flex-col gap-4">
      {attempted && incomplete && (
        <p role="alert" className="text-sm text-destructive">
          Fill in every price of a row, or leave the whole row empty.
        </p>
      )}
      {attempted && idleInvalid && (
        <p role="alert" className="text-sm text-destructive">
          Idle hours must be a whole number of at least 1.
        </p>
      )}
      {save.isError && (
        <p role="alert" className="text-sm text-destructive">
          {errorText(save.error)}
        </p>
      )}
      <Panel
        title="Gate"
        description="The regression gate a batch must pass. Empty leaves the gate off."
        className="flex flex-wrap items-start gap-6"
      >
        <div className="flex gap-3">
          <Field id="settings-k" label={<Term term="k" />}>
            <Input id="settings-k" aria-label="k" type="number" min={1} className="w-24" value={k} onChange={(e) => setK(e.target.value)} />
          </Field>
          <Field id="settings-threshold" label={<Term term="threshold">Threshold</Term>}>
            <Input
              id="settings-threshold"
              aria-label="Threshold"
              type="number"
              min={0}
              max={1}
              step="any"
              className="w-24"
              value={threshold}
              onChange={(e) => setThreshold(e.target.value)}
            />
          </Field>
        </div>
        <LastAABox last={settings.last_aa ?? null} />
      </Panel>
      <Panel
        title="Prices"
        description="EUR per million tokens, for each model the sim, the judge and the stored sessions run on."
        className="overflow-x-auto"
      >
        <table className="w-max text-sm">
          <thead className="text-xs text-muted-foreground">
            <tr>
              <th className="min-w-48 py-1 pr-2 pl-0 text-left font-medium">Model</th>
              {PRICE_FIELDS.map(([, label]) => (
                <th key={label} className="px-2 py-1 text-left font-medium">
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Object.entries(cells).map(([model, rates]) => (
              <tr key={model}>
                <td className="min-w-48 py-1 pr-2 pl-0 whitespace-nowrap">
                  <span className="block text-xs font-medium">{roleLabel(settings.price_roles?.[model])}</span>
                  <span className="font-mono text-xs text-muted-foreground">{model}</span>
                </td>
                {PRICE_FIELDS.map(([field, label]) => (
                  <td key={field} className="px-2 py-1">
                    <Input
                      aria-label={`${model} ${field.replace("_", "-")}`}
                      type="number"
                      min={0}
                      step="any"
                      className="w-28"
                      title={label}
                      value={rates[field]}
                      onChange={(e) => setCell(model, field, e.target.value)}
                    />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
      <Panel
        title="Retention"
        description="How long spans and eval sessions are kept, 90 days by default. Save an empty field to keep everything."
      >
        <Field id="settings-retention" label="Days">
          <Input
            id="settings-retention"
            aria-label="Retention days"
            type="number"
            min={1}
            className="w-24"
            value={retention}
            onChange={(e) => setRetention(e.target.value)}
          />
        </Field>
      </Panel>
      <Panel title="Sessions" description="Hours without activity after which an unfinished session counts as abandoned.">
        <Field id="settings-idle" label="Idle hours">
          <Input
            id="settings-idle"
            aria-label="Idle hours"
            aria-invalid={attempted && idleInvalid}
            type="number"
            min={1}
            className="w-24"
            value={idle}
            onChange={(e) => setIdle(e.target.value)}
          />
        </Field>
      </Panel>
    </form>
  )
}

/** A titled box in the Overview's card style, a landmark named by its title. */
function Panel({
  title,
  description,
  className,
  children,
}: {
  title: string
  description: string
  className?: string
  children: ReactNode
}) {
  return (
    <section aria-label={title} className="flex flex-col gap-3 rounded-md border border-border p-3">
      <div className="flex flex-col gap-0.5">
        <h2 className="text-sm font-medium">{title}</h2>
        <p className="text-sm text-muted-foreground">{description}</p>
      </div>
      <div className={className}>{children}</div>
    </section>
  )
}

/** A visible label over its input, whose own `aria-label` keeps a `<Term>` tooltip out of the name. */
function Field({ id, label, children }: { id: string; label: ReactNode; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label className="text-sm font-medium" htmlFor={id}>
        {label}
      </label>
      {children}
    </div>
  )
}

function LastAABox({ last }: { last: LastAA | null }) {
  return (
    <section aria-label="Last A/A" className="flex flex-col gap-1 rounded-md border border-border p-3 text-sm">
      <h3 className="text-xs font-medium text-muted-foreground">
        Last <Term term="A/A" />
      </h3>
      {last ? (
        <>
          <dl className="grid grid-cols-[max-content_max-content] gap-x-4 gap-y-0.5 tabular-nums">
            <dt className="text-muted-foreground">Rate A</dt>
            <dd>{formatPercent(last.rate_a)}</dd>
            <dt className="text-muted-foreground">Rate B</dt>
            <dd>{formatPercent(last.rate_b)}</dd>
            <dt className="text-muted-foreground">Diff</dt>
            <dd>
              {formatPoints(last.diff)}{" "}
              <span className="text-muted-foreground">
                (<Term term="interval">{formatAAInterval(last.interval)}</Term>)
              </span>
            </dd>
          </dl>
          <Link
            to={`/evals/batches/${encodeURIComponent(last.batch)}`}
            className="font-mono text-xs underline underline-offset-2"
          >
            {last.batch}
          </Link>
        </>
      ) : (
        <p className="text-muted-foreground">No A/A batch yet</p>
      )}
    </section>
  )
}

/** The diff's interval as signed points. */
function formatAAInterval(interval: readonly number[] | null | undefined): string {
  if (!interval || interval.length < 2) return "–"
  const pts = (v: number) => {
    const n = Math.round(v * 100)
    return `${n > 0 ? "+" : ""}${n}`
  }
  return `${pts(interval[0])} to ${pts(interval[1])} pts`
}

function ConnectionsCard() {
  const { data, error, isError, refetch } = useConnections()
  return (
    <Panel
      title="Connections"
      description="What the console reaches and how it is set up. Read-only."
    >
      {data ? (
        <ConnectionsBody connections={data} />
      ) : isError ? (
        <ErrorState error={error} refetch={refetch} />
      ) : (
        <LoadingState label="Checking connections…" />
      )}
    </Panel>
  )
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="contents">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0">{children}</dd>
    </div>
  )
}

function SetBadge({ set, note }: { set: boolean; note?: string }) {
  return (
    <span className="flex items-center gap-2">
      <Badge variant={set ? "secondary" : "outline"}>{set ? "set" : "not set"}</Badge>
      {note && <span className="text-xs text-muted-foreground">{note}</span>}
    </span>
  )
}

function ConnectionsBody({ connections: c }: { connections: Connections }) {
  return (
    <dl className="grid grid-cols-[max-content_1fr] items-center gap-x-6 gap-y-2 text-sm">
      <Row label="App URL">
        <span className="font-mono text-xs break-all">{c.app_url}</span>
      </Row>
      <Row label="Version">
        <span className="font-mono text-xs">{c.app_version ?? "–"}</span>
      </Row>
      <Row label="Admin">{c.admin == null ? "–" : c.admin ? "yes" : "no"}</Row>
      {c.app_error && (
        <Row label="App error">
          <span className="text-destructive break-words">{c.app_error}</span>
        </Row>
      )}
      <Row label="Telemetry">
        {c.telemetry.length === 0 ? (
          <span className="text-muted-foreground">No turns received yet</span>
        ) : (
          <ul className="flex flex-col gap-1">
            {c.telemetry.map((t) => (
              <li key={t.source} className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs">{t.source}</span>
                <Badge variant={t.level === "content" ? "secondary" : "outline"}>{t.level}</Badge>
                <span className="text-xs text-muted-foreground">last seen {formatTimestamp(t.last_seen)}</span>
              </li>
            ))}
          </ul>
        )}
      </Row>
      <Row label="Sim key">
        <SetBadge set={c.sim_key_set} />
      </Row>
      <Row label="Judge key">
        <SetBadge set={c.judge_key_set} note="shared with sim" />
      </Row>
      <Row label="Receiver token">
        <SetBadge set={c.receiver_token_set} />
      </Row>
      <Row label="Untrusted senders this week">
        <span className="tabular-nums">{c.untrusted_senders_week}</span>
      </Row>
    </dl>
  )
}
