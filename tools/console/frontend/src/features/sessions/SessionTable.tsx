/** The session rows table the Sessions page and the Review queue share. */
import type { ReactNode } from "react"
import { useNavigate } from "react-router"
import { OutcomeChip } from "@/components/OutcomeChip"
import { StageBar } from "@/components/StageBar"
import { Badge } from "@/components/ui/badge"
import type { SessionRow } from "@/lib/api/client"
import { relativeTime } from "@/lib/format"

const HASH_PREFIX_LENGTH = 8
const SHORT_ID_LENGTH = 8

interface SessionTableProps {
  rows: SessionRow[]
  /** An extra last column: its header and the cell of each row, by index. */
  extra?: { header: string; cell: (index: number) => ReactNode }
}

export function SessionTable({ rows, extra }: SessionTableProps) {
  const navigate = useNavigate()
  return (
    <table className="w-full text-sm whitespace-nowrap">
      <thead className="sticky top-0 bg-canvas text-xs text-muted-foreground">
        <tr className="border-b border-border">
          <th className="px-3 py-2 text-left font-medium">Session</th>
          <th className="px-3 py-2 text-left font-medium">Source</th>
          <th className="px-3 py-2 text-left font-medium">User</th>
          <th className="px-3 py-2 text-left font-medium">Stage</th>
          <th className="px-3 py-2 text-left font-medium">Outcome</th>
          <th className="px-3 py-2 text-left font-medium">Signals</th>
          <th className="px-3 py-2 text-right font-medium">Turns</th>
          <th className="px-3 py-2 text-left font-medium">Last activity</th>
          {extra && <th className="px-3 py-2 text-left font-medium">{extra.header}</th>}
        </tr>
      </thead>
      <tbody>
        {rows.map((session, index) => (
          <tr
            key={session.id}
            className="cursor-pointer border-b border-border last:border-0 hover:bg-muted/50"
            onClick={() => navigate(`/sessions/${encodeURIComponent(session.id)}`)}
          >
            <td className="px-3 py-2">
              {session.name ?? <span className="font-mono text-xs">{session.id.slice(0, SHORT_ID_LENGTH)}</span>}
            </td>
            <td className="px-3 py-2">{session.source}</td>
            <td className="px-3 py-2 font-mono text-xs" title={session.user_hash ?? undefined}>
              {session.user_hash ? session.user_hash.slice(0, HASH_PREFIX_LENGTH) : "–"}
            </td>
            <td className="px-3 py-2">
              <StageBar stage={session.stage} />
            </td>
            <td className="px-3 py-2">
              <OutcomeChip outcome={session.outcome} />
            </td>
            <td className="px-3 py-2">
              <div className="flex gap-1">
                {session.signals.map((sig) => (
                  <Badge key={sig.kind} variant="warning">
                    {sig.kind} {sig.count}
                  </Badge>
                ))}
              </div>
            </td>
            <td className="px-3 py-2 text-right">{session.turns}</td>
            <td className="px-3 py-2 text-muted-foreground">{relativeTime(session.last_activity)}</td>
            {extra && <td className="px-3 py-2">{extra.cell(index)}</td>}
          </tr>
        ))}
      </tbody>
    </table>
  )
}
