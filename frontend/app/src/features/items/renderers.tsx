/** What differs between the item kinds. */
import type { ComponentType } from "react"
import { ChartBody, TableBody, type BodyProps } from "./bodies"
import type { ItemKind } from "./kind"

export interface ItemRenderer {
  about: string
  /** Whether the header offers Download PNG. */
  png: boolean
  Body: ComponentType<BodyProps>
}

export const ITEM_RENDERERS: Record<ItemKind, ItemRenderer> = {
  chart: { about: "About this chart", png: true, Body: ChartBody },
  table: { about: "About this table", png: false, Body: TableBody },
}
