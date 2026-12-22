import { Check, X } from "lucide-react"
import { isNumericDtype } from "@/lib/dtype"
import { formatNumber } from "@/lib/format"
import { Swatch } from "@/components/ui/swatch"

/** Carrier identity swatch, shared by table, inspector and map legend. */
export function CarrierSwatch({ color, className }: { color: string; className?: string }) {
  return <Swatch variant="carrier" color={color} className={className} />
}

/** One component field rendered by dtype: dash, check, carrier swatch or number. */
export function ComponentValue({
  column,
  value,
  dtype,
  colorFor,
}: {
  column: string
  value: unknown
  dtype?: string
  colorFor: (c: string) => string
}) {
  if (value === null || value === undefined || value === "") {
    return <span className="text-muted-foreground/60">–</span>
  }
  if (typeof value === "boolean" || dtype === "bool") {
    return value ? (
      <Check role="img" aria-label="true" className="size-3.5 text-success" />
    ) : (
      <X role="img" aria-label="false" className="size-3.5 text-muted-foreground/50" />
    )
  }
  if (column === "carrier" && typeof value === "string") {
    return (
      <span className="flex items-center gap-1.5">
        <CarrierSwatch color={colorFor(value)} />
        {value}
      </span>
    )
  }
  if (typeof value === "number" || isNumericDtype(dtype)) {
    return <span className="tabular-nums">{formatNumber(value)}</span>
  }
  return <span className="break-all">{String(value)}</span>
}
