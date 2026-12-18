/**
 * The Inbox page, feedback reports newest first, filterable by kind, source and
 * triage status through the URL (`?kind=bug&source=dev&status=filed`). Unseen
 * reports carry a `new` marker.
 */
import { useMemo } from "react"
import { Link, useNavigate, useSearchParams } from "react-router"
import { Header } from "@/components/shell/Header"
import { PageHeader } from "@/components/shell/PageHeader"
import { EmptyState, ErrorState, LoadingState } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { useInbox, type InboxFilters } from "@/lib/api/queries"
import { formatTimestamp } from "@/lib/format"

const ALL = "__all__"
const KINDS = ["bug", "idea", "other"] as const

const KIND_ITEMS = [{ value: ALL, label: "All kinds" }, ...KINDS.map((k) => ({ value: k, label: k }))]

const STATUSES = ["untriaged", "filed", "dismissed"] as const
const STATUS_ITEMS = [{ value: ALL, label: "All statuses" }, ...STATUSES.map((s) => ({ value: s, label: s }))]

type Status = (typeof STATUSES)[number]
const isStatus = (v: string | null): v is Status => STATUSES.includes(v as Status)

type Kind = (typeof KINDS)[number]
const isKind = (v: string | null): v is Kind => KINDS.includes(v as Kind)

const sessionHref = (id: string) => `/sessions/${encodeURIComponent(id)}`

export function InboxPage() {
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const rawKind = searchParams.get("kind")
  const rawStatus = searchParams.get("status")
  const filters: InboxFilters = {
    kind: isKind(rawKind) ? rawKind : undefined,
    status: isStatus(rawStatus) ? rawStatus : undefined,
    service_name: searchParams.get("source") ?? undefined,
  }

  // The unfiltered list backs the source options, so choosing a filter never shrinks them.
  const { data: all } = useInbox()
  const { data: reports, isPending, isError, error, refetch } = useInbox(filters)

  const sourceItems = useMemo(() => {
    const names = Array.from(new Set((all ?? []).map((r) => r.service_name))).sort()
    return [{ value: ALL, label: "All sources" }, ...names.map((n) => ({ value: n, label: n }))]
  }, [all])

  const setFilter = (key: "kind" | "source" | "status", value: string) => {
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
      <PageHeader title="Inbox">
        <Badge variant="outline">
          {reports?.length ?? 0} report{reports?.length === 1 ? "" : "s"}
        </Badge>
      </PageHeader>
      <div className="flex items-center gap-2 border-b border-border px-3 py-2">
        <Select value={filters.kind ?? ALL} onValueChange={(v) => v && setFilter("kind", v)} items={KIND_ITEMS}>
          <SelectTrigger aria-label="Kind" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {KIND_ITEMS.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select
          value={filters.service_name ?? ALL}
          onValueChange={(v) => v && setFilter("source", v)}
          items={sourceItems}
        >
          <SelectTrigger aria-label="Source" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {sourceItems.map((item) => (
              <SelectItem key={item.value} value={item.value} className={item.value === ALL ? "" : "font-mono"}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select
          value={filters.status ?? ALL}
          onValueChange={(v) => v && setFilter("status", v)}
          items={STATUS_ITEMS}
        >
          <SelectTrigger aria-label="Status" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {STATUS_ITEMS.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <main className="min-h-0 flex-1 overflow-auto">
        {isError && !reports ? (
          <ErrorState error={error} refetch={refetch} />
        ) : isPending ? (
          <LoadingState label="Loading reports…" />
        ) : reports && reports.length > 0 ? (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-12">
                  <span className="sr-only">New</span>
                </TableHead>
                <TableHead>Kind</TableHead>
                <TableHead>Source</TableHead>
                <TableHead>Trust</TableHead>
                <TableHead>Reporter</TableHead>
                <TableHead>Status</TableHead>
                <TableHead>Issue</TableHead>
                <TableHead>Note</TableHead>
                <TableHead>Received</TableHead>
                <TableHead>Session</TableHead>
                <TableHead className="w-full">Comment</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {reports.map((report) => (
                <TableRow
                  key={report.id}
                  className="cursor-pointer"
                  onClick={() => navigate(`/inbox/${encodeURIComponent(report.id)}`)}
                >
                  <TableCell>
                    {!report.seen && <Badge>new</Badge>}
                  </TableCell>
                  <TableCell>
                    <Badge variant="outline">{report.kind}</Badge>
                  </TableCell>
                  <TableCell>
                    <span className="flex items-center gap-1">
                      <span className="font-mono text-xs">{report.service_name}</span>
                      {report.origin === "assistant" && <Badge variant="outline">assistant</Badge>}
                    </span>
                  </TableCell>
                  <TableCell>
                    <Badge variant={report.trusted ? "secondary" : "outline"}>
                      {report.trusted ? "trusted" : "untrusted"}
                    </Badge>
                  </TableCell>
                  <TableCell>{report.reporter}</TableCell>
                  <TableCell>
                    <Badge variant="outline">{report.status}</Badge>
                  </TableCell>
                  <TableCell>{report.issue != null && `#${report.issue}`}</TableCell>
                  <TableCell className="max-w-48 truncate text-muted-foreground" title={report.note ?? undefined}>
                    {report.note}
                  </TableCell>
                  <TableCell className="text-muted-foreground">
                    {formatTimestamp(report.received_at)}
                  </TableCell>
                  <TableCell>
                    {report.has_spans && report.session_id && (
                      <Link
                        to={sessionHref(report.session_id)}
                        className="underline underline-offset-2"
                        onClick={(e) => e.stopPropagation()}
                      >
                        Open session
                      </Link>
                    )}
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    <div className="line-clamp-2 min-w-48 break-words">{report.comment}</div>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : (
          <div className="p-4">
            <EmptyState>No reports.</EmptyState>
          </div>
        )}
      </main>
    </div>
  )
}
