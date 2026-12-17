/** The home page: a tile per tier, the running batch, reviews, reports and receiver health. */
import type { ReactNode } from "react"
import { Link } from "react-router"
import { Header } from "@/components/shell/Header"
import { BatchProgress } from "@/components/BatchProgress"
import { GateBadge } from "@/components/GateBadge"
import { StateBadge } from "@/components/StateBadge"
import { Term } from "@/components/Term"
import { EmptyState, ErrorState, LoadingState } from "@/components/states"
import { useBatch, useOverview } from "@/lib/api/queries"
import { batchHref } from "@/lib/segment"
import { formatEuro,
  formatInterval,
  formatPercent,
  formatPoints,
  formatTimestamp,
  isOlderThan,
  relativeTime,
  shortCommit,
 } from "@/lib/format"

// Derived from the hook because openapi-fetch widens the interval tuple.
type OverviewData = NonNullable<ReturnType<typeof useOverview>["data"]>
type TierLatest = OverviewData["tiers"][number]
type BatchSummary = OverviewData["active"][number]
type SourceHealth = OverviewData["sources"][number]

const MAX_FLIPS = 5
const SILENT_AFTER_MS = 24 * 3600_000


function Section({ title, children }: { title: ReactNode; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="text-sm font-medium">{title}</h2>
      {children}
    </section>
  )
}

function Stat({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <div className="flex flex-col">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="tabular-nums">{children}</dd>
    </div>
  )
}

function Flips({ batch, tier }: { batch: string; tier: string }) {
  const { data, error, refetch } = useBatch(batch)
  if (error && !data) return <ErrorState error={error} refetch={refetch} />
  const flips = (data?.flips ?? []).filter((f) => f.tier === tier)
  if (flips.length === 0) return null
  return (
    <ul className="flex flex-col gap-0.5 text-xs" aria-label="Flipped cases">
      {flips.slice(0, MAX_FLIPS).map((f) => (
        <li key={`${f.tier}/${f.case_name}`} className="flex gap-2">
          <span className="font-mono">{f.case_name}</span>
          <span className={f.change === "recovered" ? "text-muted-foreground" : "text-destructive"}>
            {f.change === "recovered" ? "recovered" : "now failing"}
          </span>
        </li>
      ))}
      {flips.length > MAX_FLIPS && <li className="text-muted-foreground">{`+${flips.length - MAX_FLIPS} more`}</li>}
    </ul>
  )
}

function TierTile({ latest }: { latest: TierLatest }) {
  const { tier, batch } = latest
  const numbers = batch.numbers
  const tierNumbers = numbers?.tiers.find((t) => t.tier === tier)
  const delta = batch.change?.tiers.find((t) => t.tier === tier)
  return (
    <article data-testid={`tier-${tier}`} className="flex flex-col gap-2 rounded-md border border-border p-3">
      <header className="flex items-baseline justify-between gap-2">
        <h3 className="font-medium">{tier}</h3>
        {numbers && <GateBadge gate={numbers.gate} />}
      </header>
      <dl className="grid grid-cols-2 gap-2 text-sm">
        <Stat label="Pass rate">
          <span className="text-2xl font-semibold tabular-nums">{formatPercent(tierNumbers?.pass_rate)}</span>
        </Stat>
        <Stat label={<Term term="interval">Interval</Term>}>
          {formatInterval(tierNumbers?.interval)}
        </Stat>
        <Stat label="Change">{delta ? formatPoints(delta.diff) : "–"}</Stat>
        <Stat label={<Term term="pass^k" />}>{formatPercent(tierNumbers?.pass_k)}</Stat>
        <Stat label="Date">{formatTimestamp(batch.finished_at)}</Stat>
        <Stat label="Commit">
          <span className="font-mono">{shortCommit(batch.app_commit)}</span>
        </Stat>
        <Stat label="Cost">{formatEuro(numbers?.spend.cost_eur)}</Stat>
      </dl>
      <Flips batch={batch.batch} tier={tier} />
      <Link to={batchHref(batch.batch)} className="text-xs underline underline-offset-2">
        {`Batch ${batch.batch}`}
      </Link>
    </article>
  )
}

function ActiveBatch({ batch }: { batch: BatchSummary }) {
  const progress = batch.progress
  return (
    <li data-testid={`active-${batch.batch}`} className="flex items-center gap-3 text-sm">
      <span className="font-medium">{batch.schedule_name ?? batch.batch}</span>
      <StateBadge state={batch.state} />
      <BatchProgress progress={progress} />
      <Link to={batchHref(batch.batch)} className="text-xs underline underline-offset-2">
        {`Batch ${batch.batch}`}
      </Link>
    </li>
  )
}

function Source({ source }: { source: SourceHealth }) {
  return (
    <li data-testid={`source-${source.source}`} className="flex items-center gap-3 text-sm">
      <span className="font-mono">{source.source}</span>
      <span className="text-muted-foreground">{relativeTime(source.last_span_at)}</span>
      {isOlderThan(source.last_span_at, SILENT_AFTER_MS) && <span className="text-destructive">silent</span>}
    </li>
  )
}

export function OverviewPage() {
  const { data, error, refetch, isPending } = useOverview()

  let body: ReactNode
  if (isPending) body = <LoadingState />
  else if (!data) body = <ErrorState error={error} refetch={refetch} />
  else {
    body = (
      <div className="flex flex-col gap-6 p-4">
        <Section
          title={
            <>
              Latest by <Term term="tier" />
            </>
          }
        >
          {data.tiers.length === 0 ? (
            <EmptyState>No tiers have a finished batch yet.</EmptyState>
          ) : (
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {data.tiers.map((t) => (
                <TierTile key={t.tier} latest={t} />
              ))}
            </div>
          )}
        </Section>
        <Section title="Running batch">
          {data.active.length === 0 ? (
            <EmptyState>No batch is running.</EmptyState>
          ) : (
            <ul className="flex flex-col gap-1">
              {data.active.map((b) => (
                <ActiveBatch key={b.batch} batch={b} />
              ))}
            </ul>
          )}
        </Section>
        <Section title="Sessions to review">
          {data.unlabelled_reviews === null ? (
            <p className="text-sm text-muted-foreground">
              The review queue arrives with Sessions.{" "}
              <Link to="/sessions" className="underline underline-offset-2">
                Open Sessions
              </Link>
            </p>
          ) : (
            <p className="text-sm">{data.unlabelled_reviews}</p>
          )}
        </Section>
        <Section title="New reports">
          <Link to="/inbox" className="text-sm underline underline-offset-2">
            {`${data.new_reports} new reports`}
          </Link>
        </Section>
        <Section title="Receiver health">
          {data.sources.length === 0 ? (
            <EmptyState>No sources have sent spans yet.</EmptyState>
          ) : (
            <ul className="flex flex-col gap-1">
              {data.sources.map((s) => (
                <Source key={s.source} source={s} />
              ))}
            </ul>
          )}
        </Section>
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col">
      <Header />
      <main className="min-h-0 flex-1 overflow-auto">{body}</main>
    </div>
  )
}
