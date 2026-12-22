/** What a layer shows beside the map: its legend and the text of a hovered mark. */
import type { LegendProps } from "@/components/map"

export interface LegendItem {
  color: string
  label: string
}

export interface LayerLegend {
  name: string
  unit: string | undefined
  scale:
    | { kind: "ramp"; gradient: string; low: string; high: string }
    | { kind: "bands"; pieces: LegendItem[] }
    | { kind: "categories"; items: LegendItem[] }
    | null
  hint: string | null
}

/** The props of the shared map legend for a layer's legend. */
export function legendFromLayer(l: LayerLegend): LegendProps {
  const { name, unit, scale, hint } = l
  const swatch = (item: LegendItem) => ({ id: item.label, color: item.color, label: item.label })
  return {
    name,
    unit,
    hint,
    compact: true,
    swatches: scale?.kind === "categories" ? scale.items.map(swatch) : undefined,
    bands: scale?.kind === "bands" ? scale.pieces.map(swatch) : undefined,
    ramps:
      scale?.kind === "ramp"
        ? [{ gradient: scale.gradient, low: scale.low, high: scale.high }]
        : undefined,
  }
}

/** A hovered value split for display: the number to set in bold and the unit beside it. */
export interface HoverValue {
  number: string
  unit: string
}

export type LayerHover =
  | {
      kind: "cell"
      name: string
      where: string
      value: HoverValue | null
      category: LegendItem | null
    }
  | {
      kind: "feature"
      name: string
      category: LegendItem | null
      value: HoverValue | null
    }
  | {
      kind: "pie"
      name: string
      where: string
      total: HoverValue
      slices: { item: LegendItem; value: HoverValue }[]
    }
  | {
      /** A network layer's bus, by its row in the payload's locations. */
      kind: "bus"
      name: string
      index: number
    }
  | {
      /** A network layer's branch, by its row in the payload's edges. */
      kind: "edge"
      name: string
      index: number
    }
