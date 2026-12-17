/** Evals / Batch: one batch's header, numbers, flips, case by trial grid, compare and actions. */
import { useEffect, useRef, type ReactNode } from "react"
import { Link, Outlet, useLocation, useNavigate, useSearchParams } from "react-router"
import { BatchProgress } from "@/components/BatchProgress"
import { GateBadge } from "@/components/GateBadge"
import { StateBadge } from "@/components/StateBadge"
import { Term } from "@/components/Term"
import { Header } from "@/components/shell/Header"
import { EmptyState, ErrorState, LoadingState, NotFound } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { ApiError, type Flip, type TrialView } from "@/lib/api/client"
import {
  isActive,
  useBatch,
  useBatches,
  useBatchTrials,
  useCancelBatch,
  useCompare,
  useRunSchedule,
} from "@/lib/api/queries"
import {
  errorText,
  formatEuro,
  formatInterval,
  formatPercent,
  formatPoints,
  formatTimestamp,
  shortCommit,
} from "@/lib/format"
import { trialLabel } from "@/lib/trial"
import { batchHref, useSegmentParam } from "@/lib/segment"
import type { TermKey } from "@/lib/terms"

type BatchDetail = NonNullable<ReturnType<typeof useBatch>["data"]>

/** A case link that keeps the page's query, so an open `?against=` comparison survives. */
const caseHref = (batch: string, name: string, search: string) => ({
  pathname: `${batchHref(batch)}/cases/${encodeURIComponent(name)}`,
  search,
})

type TrialState = "passed" | "failed" | "not-counted" | "reused" | "pending"

const SQUARE_CLASS: Record<TrialState, string> = {
  passed: "bg-success",
  failed: "bg-destructive",
  "not-counted": "bg-muted-foreground/40",
  reused: "bg-info",
  pending: "border border-dashed border-muted-foreground bg-transparent",
}

const LEGEND: [TrialState, string][] = [
  ["passed", "Passed"],
  ["failed", "Failed"],
  ["not-counted", "Not counted"],
  ["reused", "Reused from an earlier batch"],
  ["pending", "Pending"],
]

const UNCOUNTED_STATUSES = ["sim-error", "infra", "budget"]

/** A recorded trial is graded before it is stored, so no grade means it never counts. */
function trialState(t: TrialView): TrialState {
  if (t.reused) return "reused"
  if (t.passed === true) return "passed"
  if (t.passed === false) return "failed"
  return "not-counted"
}

function Page({ batch, children }: { batch: string; children: ReactNode }) {
  return (
    <div className="flex h-full flex-col">
      <Header
        breadcrumb={
          <span>
            <Link to="/evals/batches" className="underline underline-offset-2">
              Batches
            </Link>{" "}
            / <span className="font-mono">{batch}</span>
          </span>
        }
      />
      {children}
    </div>
  )
}

function Pin({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="flex flex-col">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-sm">{children}</dd>
    </div>
  )
}

function BatchHeader({ batch, data }: { batch: string; data: BatchDetail }) {
  const navigate = useNavigate()
  const run = useRunSchedule()
  const cancel = useCancelBatch()
  const active = isActive(data)
  const error = cancel.error ?? run.error
  return (
    <div data-testid="batch-header" className="flex flex-col gap-3 border-b border-border p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="font-mono text-lg font-medium">{batch}</h1>
        <StateBadge state={data.state} />
        {data.aa && (
          <Badge variant="outline">
            <Term term="A/A" />
          </Badge>
        )}
        {data.numbers && <GateBadge gate={data.numbers.gate} />}
        {active && <BatchProgress progress={data.progress} />}
        <div className="ml-auto flex items-center gap-2">
          {data.schedule_id !== null && (
            <Button
              variant="outline"
              size="sm"
              disabled={run.isPending}
              onClick={() =>
                run.mutate(data.schedule_id as number, {
                  onSuccess: (row) => navigate(batchHref(row.batch)),
                })
              }
            >
              Run again
            </Button>
          )}
          {active && (
            <Button variant="outline" size="sm" disabled={cancel.isPending} onClick={() => cancel.mutate(batch)}>
              Cancel
            </Button>
          )}
        </div>
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {errorText(error)}
        </p>
      )}
      <dl className="flex flex-wrap gap-x-6 gap-y-2">
        <Pin label="App commit">
          <span className="font-mono">{shortCommit(data.app_commit)}</span>
        </Pin>
        {Object.keys(data.models).length > 0 && (
          <Pin label="Models">
            {Object.entries(data.models).map(([role, model]) => (
              <div key={role} className="flex gap-2">
                <span className="text-muted-foreground">{role}</span>
                <span className="font-mono">{model ?? "–"}</span>
              </div>
            ))}
          </Pin>
        )}
        <Pin label="Trigger">{data.trigger ?? "–"}</Pin>
        <Pin label="Schedule">{data.schedule_name ?? "–"}</Pin>
        <Pin label="Queued">{formatTimestamp(data.queued_at)}</Pin>
        <Pin label="Started">{formatTimestamp(data.started_at)}</Pin>
        <Pin label="Finished">{formatTimestamp(data.finished_at)}</Pin>
      </dl>
    </div>
  )
}

function Card({ title, children }: { title: ReactNode; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1 rounded-md border border-border p-3">
      <h2 className="text-xs font-medium text-muted-foreground">{title}</h2>
      {children}
    </div>
  )
}

function NumberCards({ numbers }: { numbers: NonNullable<BatchDetail["numbers"]> }) {
  const reasons: Record<string, number> = {}
  for (const t of numbers.tiers) for (const [k, n] of Object.entries(t.uncounted)) reasons[k] = (reasons[k] ?? 0) + n
  const { spend } = numbers
  return (
    <div className="grid grid-cols-1 items-start gap-3 p-4 sm:grid-cols-2 lg:grid-cols-4">
      <Card title="Pass rate">
        {numbers.tiers.map((t) => (
          <div key={t.tier} className="flex flex-wrap items-baseline gap-x-2 tabular-nums">
            <span className="text-xs text-muted-foreground">{t.tier}</span>
            <span className="text-2xl font-semibold tabular-nums">{formatPercent(t.pass_rate)}</span>
            <span className="text-xs text-muted-foreground">{formatInterval(t.interval)}</span>
          </div>
        ))}
      </Card>
      <Card
        title={
          <>
            <Term term="pass^k" />
          </>
        }
      >
        {numbers.tiers.map((t) => (
          <div key={t.tier} className="flex flex-wrap items-baseline gap-x-2 tabular-nums">
            <span className="text-xs text-muted-foreground">{t.tier}</span>
            <span className="text-2xl font-semibold tabular-nums">{formatPercent(t.pass_k)}</span>
            <span className="text-xs text-muted-foreground">{`${t.pass_k_cases} cases`}</span>
          </div>
        ))}
      </Card>
      <Card title="Not counted">
        {Object.keys(reasons).length === 0 && <span className="text-2xl font-semibold tabular-nums">0</span>}
        {Object.entries(reasons).map(([reason, n]) => (
          <div key={reason} className="flex items-baseline gap-2 tabular-nums">
            <span className="text-2xl font-semibold tabular-nums">{n}</span>
            <span className="text-xs text-muted-foreground">
              {UNCOUNTED_STATUSES.includes(reason) ? <Term term={reason as TermKey} /> : reason}
            </span>
          </div>
        ))}
      </Card>
      <Card title="Cost">
        <span className="text-2xl font-semibold tabular-nums">{formatEuro(spend.cost_eur)}</span>
        <span className="text-xs text-muted-foreground">
          {`${spend.tokens.input + spend.tokens.output} tokens, ${formatPercent(spend.cache.cache_hit_rate)} cache hit`}
        </span>
      </Card>
    </div>
  )
}

function FlipList({ batch, flips, label }: { batch: string; flips: Flip[]; label: string }) {
  const { search } = useLocation()
  if (flips.length === 0) return null
  return (
    <div>
      <h3 className="text-xs font-medium text-muted-foreground">{label}</h3>
      <ul className="text-sm">
        {flips.map((f) => (
          <li key={`${f.tier}/${f.case_name}`} className="flex items-baseline gap-2">
            <Link to={caseHref(batch, f.case_name, search)} className="underline underline-offset-2">
              {f.case_name}
            </Link>
            <span className="text-xs text-muted-foreground">{f.tier}</span>
            <span className="text-xs tabular-nums">{`${f.before_passed}/${f.before_counted} → ${f.after_passed}/${f.after_counted}`}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function Flips({ batch, flips }: { batch: string; flips: Flip[] }) {
  return (
    <section data-testid="flips" className="flex flex-col gap-2 px-4 pb-4">
      <h2 className="text-sm font-medium">Changed since the previous batch</h2>
      {flips.length === 0 && <p className="text-sm text-muted-foreground">Nothing flipped.</p>}
      <FlipList batch={batch} label="Now failing" flips={flips.filter((f) => f.change === "now_failing")} />
      <FlipList batch={batch} label="Recovered" flips={flips.filter((f) => f.change === "recovered")} />
    </section>
  )
}

function Compare({ batch }: { batch: string }) {
  const [params, setParams] = useSearchParams()
  const against = params.get("against")
  const batches = useBatches()
  const compare = useCompare(batch, against)
  const others = (batches.data ?? []).filter((b) => b.batch !== batch)
  const setAgainst = (value: string | null) => {
    const next = new URLSearchParams(params)
    if (value) next.set("against", value)
    else next.delete("against")
    setParams(next)
  }
  return (
    <section className="flex flex-col gap-2 px-4 pb-4">
      <div className="flex items-center gap-2">
        <label htmlFor="compare-with" className="text-sm font-medium">
          Compare with
        </label>
        <select
          id="compare-with"
          className="h-8 rounded-md border border-input bg-background px-2 text-sm"
          value={against ?? ""}
          onChange={(e) => setAgainst(e.target.value || null)}
        >
          <option value="">–</option>
          {against && !others.some((b) => b.batch === against) && <option value={against}>{against}</option>}
          {others.map((b) => (
            <option key={b.batch} value={b.batch}>
              {b.batch}
            </option>
          ))}
        </select>
        {against && (
          <Button variant="outline" size="sm" onClick={() => setAgainst(null)}>
            Clear
          </Button>
        )}
      </div>
      {batches.isError && <ErrorState error={batches.error} refetch={batches.refetch} />}
      {against && compare.isPending && <LoadingState />}
      {against && compare.error && <ErrorState error={compare.error} refetch={compare.refetch} />}
      {against && compare.data && (
        <div className="flex flex-col gap-2">
          <ul className="text-sm tabular-nums">
            {compare.data.tiers.map((t) => (
              <li key={t.tier} className="flex gap-2">
                <span>{t.tier}</span>
                <span>{`${formatPercent(t.before)} → ${formatPercent(t.after)}`}</span>
                <span className="text-muted-foreground">{formatPoints(t.diff)}</span>
              </li>
            ))}
          </ul>
          <FlipList
            batch={batch}
            label="Now failing"
            flips={compare.data.flips.filter((f) => f.change === "now_failing")}
          />
          <FlipList
            batch={batch}
            label="Recovered"
            flips={compare.data.flips.filter((f) => f.change === "recovered")}
          />
        </div>
      )}
    </section>
  )
}

function Square({ trial, state }: { trial: TrialView; state: TrialState }) {
  const cls = `inline-block size-4 rounded-sm ${SQUARE_CLASS[state]}`
  const label = `${trial.case_name} trial ${trialLabel(trial.trial_index)}`
  if (trial.session_id) {
    return (
      <Link
        to={`/sessions/${encodeURIComponent(trial.session_id)}`}
        aria-label={label}
        title={`${label}: ${trial.status}`}
        className={cls}
      />
    )
  }
  return (
    <span
      role="img"
      aria-label={label}
      title="No session was recorded for this trial"
      className={`${cls} opacity-70`}
    />
  )
}

function Grid({
  batch,
  trials,
  active,
  caseKey,
}: {
  batch: string
  trials: TrialView[]
  active: boolean
  caseKey: string | null
}) {
  const { search } = useLocation()
  if (trials.length === 0)
    return (
      <div className="px-4 pb-4">
        <EmptyState>No trials recorded yet.</EmptyState>
      </div>
    )
  const tiers = [...new Set(trials.map((t) => t.tier))]
  const indices = [...new Set(trials.map((t) => t.trial_index))].sort((a, b) => a - b)
  return (
    <div className="flex flex-col gap-4 px-4 pb-4">
      <ul className="flex flex-wrap gap-4 text-xs text-muted-foreground">
        {LEGEND.map(([state, label]) => (
          <li key={state} className="flex items-center gap-1">
            <span className={`inline-block size-4 rounded-sm ${SQUARE_CLASS[state]}`} />
            {label}
          </li>
        ))}
      </ul>
      <div className="flex items-center gap-3 px-1 text-xs text-muted-foreground" aria-hidden>
        <span className="w-40 shrink-0 sm:w-64">Case</span>
        <span className="flex gap-1">
          {indices.map((i) => (
            <span key={i} className="w-4 text-center tabular-nums">
              {trialLabel(i)}
            </span>
          ))}
        </span>
      </div>
      {tiers.map((tier) => {
        const cases = [...new Set(trials.filter((t) => t.tier === tier).map((t) => t.case_name))]
        return (
          <div key={tier}>
            <h3 className="mb-1 text-sm font-medium">{tier}</h3>
            <ul className="flex flex-col gap-1">
              {cases.map((name) => (
                <li
                  key={name}
                  aria-current={name === caseKey ? "true" : undefined}
                  className={`flex items-center gap-3 rounded px-1 ${name === caseKey ? "bg-muted font-medium" : ""}`}
                >
                  <Link
                    to={caseHref(batch, name, search)}
                    className="w-40 shrink-0 truncate text-sm underline underline-offset-2 sm:w-64"
                  >
                    {name}
                  </Link>
                  <span className="flex gap-1">
                    {indices.map((i) => {
                      const t = trials.find((x) => x.tier === tier && x.case_name === name && x.trial_index === i)
                      if (t) return <Square key={i} trial={t} state={trialState(t)} />
                      if (active)
                        return (
                          <span
                            key={i}
                            role="img"
                            aria-label={`${name} trial ${trialLabel(i)}: pending`}
                            title="Not recorded yet"
                            className={`inline-block size-4 rounded-sm ${SQUARE_CLASS.pending}`}
                          />
                        )
                      return <span key={i} className="inline-block size-4" aria-hidden />
                    })}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )
      })}
    </div>
  )
}

function BatchView({ batch }: { batch: string }) {
  const detail = useBatch(batch)
  const active = detail.data ? isActive(detail.data) : false
  const trials = useBatchTrials(batch, active)
  const caseKey = useSegmentParam("caseKey")
  // The trials poll stops with `active`, so trials recorded after its last poll need one fetch when the batch ends.
  const wasActive = useRef(active)
  const { refetch: refetchTrials } = trials
  useEffect(() => {
    if (wasActive.current && !active) void refetchTrials()
    wasActive.current = active
  }, [active, refetchTrials])

  if (detail.error instanceof ApiError && detail.error.status === 404) return <NotFound />
  let body: ReactNode
  if (detail.isPending) body = <LoadingState />
  else if (!detail.data) body = <ErrorState error={detail.error} refetch={detail.refetch} />
  else {
    const data = detail.data
    let grid: ReactNode
    if (trials.data) grid = <Grid batch={batch} trials={trials.data} active={active} caseKey={caseKey} />
    else if (trials.error) grid = <ErrorState error={trials.error} refetch={trials.refetch} />
    else grid = <LoadingState />
    body = (
      <>
        <BatchHeader batch={batch} data={data} />
        {data.numbers && <NumberCards numbers={data.numbers} />}
        {data.change && <Flips batch={batch} flips={data.flips} />}
        <Compare batch={batch} />
        {grid}
      </>
    )
  }
  return (
    <Page batch={batch}>
      <div className="flex min-h-0 flex-1">
        {/* Below md an open case takes the full width, Close brings the batch back. */}
        <main className={`min-w-0 flex-1 overflow-auto ${caseKey !== null ? "hidden md:block" : ""}`}>{body}</main>
        <Outlet />
      </div>
    </Page>
  )
}

/** One batch, with the case panel in the outlet. */
export function BatchPage() {
  const batch = useSegmentParam("batch")
  if (batch === null) return <NotFound />
  return <BatchView batch={batch} />
}
