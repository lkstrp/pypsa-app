/** The selected layer's legend as one collapsible card on the canvas. */
import { ChevronDown, ChevronRight } from "lucide-react"
import { Legend } from "@/components/map"
import { Surface } from "@/components/ui/surface"
import { legendFromLayer, type LayerLegend } from "./layers/presentation"

export function LegendCard({
  name,
  legend,
  open,
  onOpenChange,
}: {
  name: string
  legend: LayerLegend
  open: boolean
  onOpenChange(open: boolean): void
}) {
  const Chevron = open ? ChevronDown : ChevronRight
  return (
    <Surface
      variant="float"
      render={<section />}
      aria-label="Legend card"
      className="pointer-events-auto flex max-h-64 w-52 flex-col gap-1.5 p-2"
    >
      <button
        type="button"
        aria-label={open ? "Collapse legend" : "Expand legend"}
        aria-expanded={open}
        className="flex items-center justify-between gap-2 text-left text-xs font-medium"
        onClick={() => onOpenChange(!open)}
      >
        <span className="truncate">{name}</span>
        <Chevron className="size-3.5 shrink-0" />
      </button>
      {open && <Legend {...legendFromLayer(legend)} />}
    </Surface>
  )
}
