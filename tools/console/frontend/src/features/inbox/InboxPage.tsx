/**
 * The Inbox page, feedback reports newest first, filterable by kind, service
 * and trusted. Unseen reports carry a `new` badge.
 */
import { useMemo, useState } from "react"
import { useNavigate } from "react-router"
import { Header } from "@/components/shell/Header"
import { ErrorState, LoadingState } from "@/components/states"
import { Badge } from "@/components/ui/badge"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useInbox, type InboxFilters } from "@/lib/api/queries"
import { formatTimestamp } from "@/lib/format"

const ALL = "__all__"
const COMMENT_PREVIEW = 80

const KIND_ITEMS = [
  { value: ALL, label: "All kinds" },
  { value: "bug", label: "bug" },
  { value: "idea", label: "idea" },
  { value: "other", label: "other" },
]
const TRUSTED_ITEMS = [
  { value: ALL, label: "All reports" },
  { value: "true", label: "trusted" },
  { value: "false", label: "untrusted" },
]

export function InboxPage() {
  const navigate = useNavigate()
  const [filters, setFilters] = useState<InboxFilters>({})

  // The unfiltered list backs the service options, so choosing a filter never shrinks them.
  const { data: all } = useInbox()
  const { data: reports, isPending, isError, error, refetch } = useInbox(filters)

  const serviceItems = useMemo(() => {
    const names = Array.from(new Set((all ?? []).map((r) => r.service_name))).sort()
    return [{ value: ALL, label: "All services" }, ...names.map((n) => ({ value: n, label: n }))]
  }, [all])

  const set = (patch: Partial<InboxFilters>) => setFilters((prev) => ({ ...prev, ...patch }))

  return (
    <div className="flex h-full flex-col">
      <Header breadcrumb="Inbox" />
      <div className="flex items-center gap-2 border-b border-border px-3 py-2">
        <Select
          value={filters.kind ?? ALL}
          onValueChange={(v) => v && set({ kind: v === ALL ? undefined : (v as InboxFilters["kind"]) })}
          items={KIND_ITEMS}
        >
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
          onValueChange={(v) => v && set({ service_name: v === ALL ? undefined : v })}
          items={serviceItems}
        >
          <SelectTrigger aria-label="Service" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {serviceItems.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select
          value={filters.trusted === undefined ? ALL : String(filters.trusted)}
          onValueChange={(v) => v && set({ trusted: v === ALL ? undefined : v === "true" })}
          items={TRUSTED_ITEMS}
        >
          <SelectTrigger aria-label="Trusted" size="sm">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {TRUSTED_ITEMS.map((item) => (
              <SelectItem key={item.value} value={item.value}>
                {item.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Badge variant="outline" className="ml-auto">
          {reports?.length ?? 0} report{reports?.length === 1 ? "" : "s"}
        </Badge>
      </div>
      <div className="flex-1 overflow-auto">
        {isError && !reports ? (
          <ErrorState error={error} refetch={refetch} />
        ) : isPending ? (
          <LoadingState label="Loading reports…" />
        ) : reports && reports.length > 0 ? (
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-canvas text-xs text-muted-foreground">
              <tr className="border-b border-border">
                <th className="px-3 py-2 text-left font-medium"></th>
                <th className="px-3 py-2 text-left font-medium">Kind</th>
                <th className="hidden px-3 py-2 text-left font-medium sm:table-cell">Service</th>
                <th className="hidden px-3 py-2 text-left font-medium sm:table-cell">Trusted</th>
                <th className="px-3 py-2 text-left font-medium whitespace-nowrap">Received</th>
                <th className="px-3 py-2 text-left font-medium">Comment</th>
              </tr>
            </thead>
            <tbody>
              {reports.map((report) => (
                <tr
                  key={report.id}
                  className="cursor-pointer border-b border-border last:border-0 hover:bg-muted/50"
                  onClick={() => navigate(`/inbox/${encodeURIComponent(report.id)}`)}
                >
                  <td className="px-3 py-2 align-top">{!report.seen && <Badge>new</Badge>}</td>
                  <td className="px-3 py-2 align-top">
                    <Badge variant="outline">{report.kind}</Badge>
                  </td>
                  <td className="hidden px-3 py-2 align-top font-mono text-xs whitespace-nowrap sm:table-cell">{report.service_name}</td>
                  <td className="hidden px-3 py-2 align-top sm:table-cell">
                    <Badge variant={report.trusted ? "secondary" : "outline"}>
                      {report.trusted ? "trusted" : "untrusted"}
                    </Badge>
                  </td>
                  <td className="px-3 py-2 align-top whitespace-nowrap text-muted-foreground">
                    {formatTimestamp(report.received_at)}
                  </td>
                  <td className="px-3 py-2 align-top">
                    <div className="line-clamp-2 min-w-32 break-words">
                      {report.comment.length > COMMENT_PREVIEW
                        ? `${report.comment.slice(0, COMMENT_PREVIEW)}…`
                        : report.comment}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="p-4 text-sm text-muted-foreground">No reports.</p>
        )}
      </div>
    </div>
  )
}
