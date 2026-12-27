/** Draws one table definition live, scrolling its rows when a flex column bounds its height. */
import { useEffect, useRef } from "react"
import {
  PINNED_CELL,
  TableBody,
  TableCell,
  TableComponent,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"
import { Empty, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { FileState, RenderError } from "@/features/charts"
import { fileState, useTableRender } from "@/lib/api/queries"
import type { TableDefinition, TableRenderResponse } from "@/lib/api/types"
import { formatExact } from "@/lib/format"
import { displayName, labelNote } from "@/lib/registry/carriers"
import { cn } from "@/lib/utils"

/** The height of a state frame, the skeleton's `h-60`. */
const STATE_HEIGHT = 240

const NUMERIC = "text-right tabular-nums"

const cellText = (value: TableRenderResponse["rows"][number][number], grouped: boolean) => {
  if (value === null) return "–"
  return typeof value === "number" && grouped ? formatExact(value) : String(value)
}

const counted = (n: number, noun: string) =>
  `${n.toLocaleString("en-US")} ${noun}${n === 1 ? "" : "s"}`

function footerText({ rows, columns, total_rows }: TableRenderResponse) {
  const total = counted(total_rows, "row")
  const shown =
    total_rows > rows.length ? `First ${rows.length.toLocaleString("en-US")} of ${total}` : total
  return `${shown}, ${counted(columns.length, "column")}`
}

const footerLine = (data: TableRenderResponse) =>
  [footerText(data), data.unit, ...(data.notes ?? []).map((note) => labelNote(note, displayName))]
    .filter(Boolean)
    .join(" · ")

export function TableView({
  projectId,
  definition,
  onData,
}: {
  projectId: string
  definition: TableDefinition
  /** This definition's render, once it is in, null once it is no longer shown. */
  onData?: (data: TableRenderResponse | null) => void
}) {
  const {
    data: fetched,
    error,
    isPending,
    isPlaceholderData,
    errorUpdateCount,
  } = useTableRender(projectId, definition, { throwOnError: false })
  // The placeholder after a failure is the previous definition's render, not this one's answer.
  const data = isPlaceholderData && errorUpdateCount > 0 ? undefined : fetched
  const state = fileState(error)
  const failure = error && !state ? error.message : null
  const shown = error ? undefined : data
  const current = isPlaceholderData ? undefined : shown

  const onDataRef = useRef(onData)
  onDataRef.current = onData
  useEffect(() => {
    if (!current) return
    onDataRef.current?.(current)
    return () => onDataRef.current?.(null)
  }, [current])

  return (
    <div className="flex max-h-full min-h-0 w-full flex-col">
      {!shown && !error && (isPending || isPlaceholderData) && <Skeleton className="h-60 w-full" />}
      {state && <FileState state={state} height={STATE_HEIGHT} />}
      {failure && <RenderError message={failure} height={STATE_HEIGHT} />}
      {shown && (
        <div
          aria-busy={isPlaceholderData || undefined}
          className={cn(
            "flex min-h-0 flex-col transition-opacity motion-reduce:transition-none",
            isPlaceholderData && "opacity-50",
          )}
        >
          {shown.rows.length === 0 ? (
            <Empty className="border-0">
              <EmptyHeader>
                <EmptyTitle>No rows.</EmptyTitle>
              </EmptyHeader>
            </Empty>
          ) : (
            // Not `Table`, whose own scroll box would take the sticky header away from this one.
            <div tabIndex={0} className="min-h-0 overflow-auto">
              <TableComponent>
                <TableHeader variant="sticky">
                  <TableRow>
                    {shown.columns.map((column, i) => (
                      <TableHead
                        key={i}
                        className={cn(
                          i === 0 && [PINNED_CELL, "z-pinned"],
                          column.numeric && NUMERIC,
                        )}
                      >
                        {column.name}
                      </TableHead>
                    ))}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {shown.rows.map((row, r) => (
                    <TableRow key={r} variant="row">
                      {row.map((value, i) => (
                        <TableCell
                          key={i}
                          className={cn(
                            i === 0 && PINNED_CELL,
                            shown.columns[i].numeric && NUMERIC,
                          )}
                        >
                          {cellText(
                            value,
                            // A period is a year.
                            definition.source === "statistics" &&
                              shown.columns[i].name !== "period",
                          )}
                        </TableCell>
                      ))}
                    </TableRow>
                  ))}
                </TableBody>
              </TableComponent>
            </div>
          )}
          <Separator />
          <div className="shrink-0 px-2 pt-2 text-xs text-muted-foreground tabular-nums">
            {footerLine(shown)}
          </div>
        </div>
      )}
    </div>
  )
}
