/** The Sessions page, the session list with each session's record, filtered through the URL. */
import { useMemo, useState } from "react"
import { Plus } from "lucide-react"
import { useSearchParams } from "react-router"
import { Header } from "@/components/shell/Header"
import { PageHeader } from "@/components/shell/PageHeader"
import { ErrorState, LoadingState } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useSessions } from "@/lib/api/queries"
import { NewSessionDialog } from "./NewSessionDialog"
import { SessionTable } from "./SessionTable"

const ALL = "__all__"

type FilterKey = "source" | "outcome" | "stage" | "signal"

const OUTCOMES = ["finished", "abandoned", "errored", "active", "eval"]
const STAGES = ["scoping", "bundle", "run", "results"]
const SIGNALS = ["rephrase", "regenerate", "cancel", "tool_error", "report"]

/** Distinct, sorted sources across an unfiltered row set, so choosing one filter never shrinks the source list. */
function sourcesOf(rows: { source: string }[] | undefined): string[] {
  return Array.from(new Set((rows ?? []).map((row) => row.source))).sort()
}

function FilterSelect({
  label,
  allLabel,
  value,
  options,
  onChange,
}: {
  label: string
  allLabel: string
  value: string | undefined
  options: string[]
  onChange: (value: string) => void
}) {
  const items = [{ value: ALL, label: allLabel }, ...options.map((o) => ({ value: o, label: o }))]
  // A param the list does not offer (a stale link) still shows as the selection.
  if (value && !options.includes(value)) items.push({ value, label: value })
  return (
    <Select value={value ?? ALL} onValueChange={(v) => v && onChange(v)} items={items}>
      <SelectTrigger aria-label={label} size="sm">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {items.map((item) => (
          <SelectItem key={item.value} value={item.value}>
            {item.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

export function SessionsPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const [newSessionOpen, setNewSessionOpen] = useState(false)

  const source = searchParams.get("source") ?? undefined
  const outcome = searchParams.get("outcome") ?? undefined
  const stage = searchParams.get("stage") ?? undefined
  const signal = searchParams.get("signal") ?? undefined
  const batch = searchParams.get("batch") ?? undefined

  const { data: allSessions } = useSessions()
  const { data: sessions, isPending, isError, error, refetch } = useSessions({ source, outcome, stage, signal, batch })
  const sourceOptions = useMemo(() => sourcesOf(allSessions), [allSessions])

  const setFilter = (key: FilterKey, value: string) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      if (value === ALL) next.delete(key)
      else next.set(key, value)
      return next
    })
  }

  return (
    <div className="flex h-full flex-col">
      <Header />
      <PageHeader title="Sessions">
        <Button size="sm" onClick={() => setNewSessionOpen(true)}>
          <Plus className="size-4" />
          New session
        </Button>
      </PageHeader>
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-2">
        <FilterSelect label="Source" allLabel="All sources" value={source} options={sourceOptions} onChange={(v) => setFilter("source", v)} />
        <FilterSelect label="Outcome" allLabel="All outcomes" value={outcome} options={OUTCOMES} onChange={(v) => setFilter("outcome", v)} />
        <FilterSelect label="Stage" allLabel="All stages" value={stage} options={STAGES} onChange={(v) => setFilter("stage", v)} />
        <FilterSelect label="Signal" allLabel="All signals" value={signal} options={SIGNALS} onChange={(v) => setFilter("signal", v)} />
        {batch && (
          <Badge variant="outline" className="font-mono">
            batch {batch}
          </Badge>
        )}
        <Badge variant="outline" className="ml-auto">
          {sessions?.length ?? 0} session{sessions?.length === 1 ? "" : "s"}
        </Badge>
      </div>
      <div className="flex-1 overflow-auto">
        {isError && !sessions ? (
          <ErrorState error={error} refetch={refetch} />
        ) : isPending ? (
          <LoadingState label="Loading sessions…" />
        ) : sessions && sessions.length > 0 ? (
          <SessionTable rows={sessions} />
        ) : (
          <p className="p-4 text-sm text-muted-foreground">
            {source || outcome || stage || signal || batch ? "No sessions match these filters." : "No sessions yet."}
          </p>
        )}
      </div>
      <NewSessionDialog open={newSessionOpen} onOpenChange={setNewSessionOpen} />
    </div>
  )
}
