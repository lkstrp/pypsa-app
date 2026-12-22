/** A map legend: name, unit and note, swatch and band rows, colour ramps, the ladder references and a hint, without a card around it. */
import type { ComponentProps } from "react"
import { Separator } from "@/components/ui/separator"
import { Surface } from "@/components/ui/surface"
import { Swatch } from "@/components/ui/swatch"
import { cn } from "@/lib/utils"
import { LadderLegend } from "./LadderLegend"

interface LegendSwatch {
  id: string
  color: string
  label: string
  hidden?: boolean
}

interface LegendRamp {
  label?: string
  unit?: string
  /** A CSS gradient. */
  gradient: string
  low: string
  high: string
}

export interface LegendProps {
  name: string
  unit?: string
  note?: string
  swatches?: LegendSwatch[]
  /** Makes the swatch rows toggle buttons. */
  onToggle?: (id: string) => void
  /** Swatches beyond this many collapse into a `+N more` row. */
  cap?: number
  bands?: LegendSwatch[]
  ramps?: LegendRamp[]
  ladder?: ComponentProps<typeof LadderLegend>
  hint?: string | null
  /** The map-layer look: unpadded rows and rounded, borderless swatches and ramp. */
  compact?: boolean
}

const ROW = "flex shrink-0 items-center gap-1.5 text-left text-xs"

function Rows({
  items,
  onToggle,
  cap,
  compact,
}: {
  items: LegendSwatch[]
  onToggle?: (id: string) => void
  cap?: number
  compact?: boolean
}) {
  const shown = cap === undefined ? items : items.slice(0, cap)
  const overflow = items.length - shown.length
  const pad = compact ? undefined : "px-1 py-0.5"
  const swatch = compact ? "layer" : "carrier"
  return (
    <div className={cn("flex min-h-0 flex-col overflow-y-auto", compact && "gap-0.5")}>
      {shown.map((item) =>
        onToggle ? (
          <Surface
            key={item.id}
            variant="hit"
            render={<button type="button" />}
            aria-pressed={!item.hidden}
            onClick={() => onToggle(item.id)}
            className={cn(ROW, pad, item.hidden && "opacity-40")}
          >
            <Swatch variant={swatch} color={item.color} />
            {item.label}
          </Surface>
        ) : (
          <div key={item.id} className={cn(ROW, pad, item.hidden && "opacity-40")}>
            <Swatch variant={swatch} color={item.color} />
            <span className="truncate">{item.label}</span>
          </div>
        ),
      )}
      {overflow > 0 && (
        <div className={cn("shrink-0 text-xs text-muted-foreground", pad)}>+{overflow} more</div>
      )}
    </div>
  )
}

function Ramp({ label, unit, gradient, low, high, compact }: LegendRamp & { compact?: boolean }) {
  return (
    <div className="flex flex-col gap-0.5">
      {(label || unit) && (
        <div className="flex items-baseline gap-1 text-2xs text-muted-foreground">
          <span>{label}</span>
          <span>{unit}</span>
        </div>
      )}
      <Swatch
        variant={compact ? "layer-ramp" : "ramp"}
        color={gradient}
        data-slot="colorbar-gradient"
      />
      <div className="flex justify-between text-2xs text-muted-foreground">
        <span>{low}</span>
        <span>{high}</span>
      </div>
    </div>
  )
}

export function Legend(props: LegendProps) {
  const {
    name,
    unit,
    note,
    swatches = [],
    onToggle,
    cap,
    bands = [],
    ramps = [],
    ladder,
    hint,
    compact,
  } = props
  const references = ramps.length > 0 || !!ladder
  const rows = swatches.length > 0 || bands.length > 0
  if (!name && !unit && !note && !rows && !references && !hint) return null
  return (
    <>
      <div className="shrink-0">
        <div className="text-xs font-medium">{name}</div>
        {unit !== undefined && <div className="text-2xs text-muted-foreground">{unit}</div>}
        {note && <div className="text-2xs text-muted-foreground">{note}</div>}
      </div>
      {swatches.length > 0 && (
        <Rows items={swatches} onToggle={onToggle} cap={cap} compact={compact} />
      )}
      {bands.length > 0 && <Rows items={bands} compact={compact} />}
      {references && (
        <>
          {(rows || ladder) && <Separator />}
          <div className="flex shrink-0 flex-col gap-1">
            {ramps.map((ramp, i) => (
              <Ramp key={i} {...ramp} compact={compact} />
            ))}
            {ladder && <LadderLegend {...ladder} />}
          </div>
        </>
      )}
      {hint && <div className="shrink-0 text-2xs text-muted-foreground">{hint}</div>}
    </>
  )
}
