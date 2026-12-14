/** What a layer shows beside the map: its legend and the text of a hovered mark. */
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
