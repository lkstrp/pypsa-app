/** The drawing of each item kind, reporting what its header needs. */
import { ChartView, downloadCsv, downloadEChartPng } from "@/features/charts"
import { TableView } from "@/features/tables"
import type { ChartDefinition, TableDefinition } from "@/lib/api/types"

/** What a drawn item reports to its header. */
export interface Drawn {
  networks: string[]
  unit?: string | null
  /** The drawn data table's columns, absent without one. */
  columns?: string[]
  /** Absent for an item with no picture, or none drawn. */
  png?: (name: string) => void
  /** Absent for a drawing with no data table. */
  csv?: (name: string) => void
}

export interface BodyProps {
  projectId: string
  definition: ChartDefinition | TableDefinition
  /** Null while the drawing is not this definition's. */
  onDrawn: (drawn: Drawn | null) => void
}

export function ChartBody({ projectId, definition, onDrawn }: BodyProps) {
  return (
    <ChartView
      fill
      projectId={projectId}
      definition={definition as ChartDefinition}
      onChart={(chart, payload, axisUnit) => {
        if (!payload) return onDrawn(null)
        const { data } = payload
        onDrawn({
          networks: payload.networks.map((n) => n.name),
          unit: axisUnit === undefined ? payload.unit : axisUnit,
          columns: data.kind === "table" ? data.columns : undefined,
          png: chart ? (name) => downloadEChartPng(chart, name) : undefined,
          csv: data.kind === "table" ? (name) => downloadCsv(data, name) : undefined,
        })
      }}
    />
  )
}

export function TableBody({ projectId, definition, onDrawn }: BodyProps) {
  return (
    <TableView
      projectId={projectId}
      definition={definition as TableDefinition}
      onData={(data) => {
        if (!data) return onDrawn(null)
        const { columns, rows, networks, unit } = data
        onDrawn({
          networks: networks.map((n) => n.name),
          unit,
          columns: columns.map((c) => c.name),
          csv: (name) => downloadCsv({ columns: columns.map((c) => c.name), rows }, name),
        })
      }}
    />
  )
}
