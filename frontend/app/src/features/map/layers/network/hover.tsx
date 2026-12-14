/**
 * The map's hover cards. A bus shows its signed per-carrier breakdown, an edge
 * its endpoints and source value. The host floats them in the engine's `HoverShell`.
 */
import { CarrierSwatch } from "@/components/ComponentValue"
import type { MapGeoResponse } from "@/lib/api/types"
import type { BusTable } from "./tables"
import { formatValue } from "./format"
import { breakdown } from "./glyphs"

const BREAKDOWN_CAP = 6

export function BusCard({
  index,
  geo,
  busTable,
  unit,
  colorFor,
  nameFor,
}: {
  index: number
  geo: MapGeoResponse
  busTable: BusTable | undefined
  unit: string
  colorFor: (c: string) => string
  nameFor: (c: string) => string
}) {
  const name = geo.locations.name[index]
  const bus = geo.locations.bus[index]
  const rows = busTable ? breakdown(busTable, bus).slice(0, BREAKDOWN_CAP) : []
  return (
    <>
      <div className="text-sm font-medium">{name}</div>
      {rows.length > 0 && (
        <div className="flex flex-col gap-0.5">
          {rows.map((r) => (
            <div key={r.carrier} className="flex items-center justify-between gap-3 text-xs">
              <span className="flex items-center gap-1.5">
                <CarrierSwatch color={colorFor(r.carrier)} />
                {nameFor(r.carrier)}
              </span>
              <span className="text-muted-foreground">{formatValue(r.value, unit)}</span>
            </div>
          ))}
        </div>
      )}
    </>
  )
}

export function EdgeCard({
  index,
  geo,
  branchVals,
  branchUnit,
  flowVals,
  flowUnit,
}: {
  index: number
  geo: MapGeoResponse
  /** null when the width channel is off, hiding the width line entirely. A present-but-null per-edge value still shows a dash. */
  branchVals: (number | null)[] | null
  branchUnit: string
  /** null when the flow channel is off, hiding the flow line entirely. A present-but-null per-edge value still shows a dash. */
  flowVals: (number | null)[] | null
  flowUnit: string
}) {
  const name = geo.edges.name[index]
  const loc0 = geo.edges.loc0[index]
  const loc1 = geo.edges.loc1[index]
  const value = branchVals ? (branchVals[index] ?? null) : null
  const flowVal = flowVals ? (flowVals[index] ?? null) : null
  // The width value always reads loc0 -> loc1. When a flow is active, its
  // sign decides the direction instead, negative means power actually moves
  // loc1 -> loc0.
  const reversed = flowVal !== null && flowVal < 0
  const [from, to] = reversed ? [loc1, loc0] : [loc0, loc1]
  return (
    <>
      <div className="text-sm font-medium">{name}</div>
      <div className="text-xs text-muted-foreground">
        {from} → {to}
      </div>
      {branchVals !== null && (
        <div className="text-xs">
          {value === null ? "–" : formatValue(Math.abs(value), branchUnit)}
        </div>
      )}
      {flowVals !== null && (
        <div className="text-xs text-muted-foreground">
          {flowVal === null ? "–" : formatValue(Math.abs(flowVal), flowUnit)}
        </div>
      )}
    </>
  )
}
