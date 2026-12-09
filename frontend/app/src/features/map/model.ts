import type { ComponentType } from "react"
import type { Board, BoardFigure } from "@/lib/api/types"
import type { BuiltLayer, HoverProps, LayerInstance, LayerView } from "./layers/contract"
import type { LayerHover, LayerLegend } from "./layers/presentation"
import type { ResolvedLayer } from "./layers/resolve"
import { instanceOfDefinition } from "./layers/chart-query"

function stateTextOf(state: ResolvedLayer["state"]): string | null {
  if (state.kind === "state") return state.text
  return state.kind === "ready" ? (state.notice?.text ?? null) : null
}

export interface LayerRow {
  entryId: string
  title: string
  file: string
  origin: string
  hidden: boolean
  opacity: number
  legend: LayerLegend | null
  stateText: string | null
  layer: BuiltLayer | null
  /** The instance behind the row, for the type's controls. */
  instance: LayerInstance
  /** Set when the layer is not drawn at the clock's time: "No data at <clock>, showing <shown>". */
  note?: string
}

export interface HoverBlock {
  entryId: string
  title: string
  file: string
  hover: LayerHover
  /** The type's own hover body and the view it reads, when the type has one. */
  custom?: {
    Body: ComponentType<HoverProps<unknown, unknown, unknown>>
    view: LayerView<unknown, unknown, unknown>
  }
}

function originText(figure: BoardFigure): string {
  if (figure.origin === "asked") return "Asked for in chat"
  if (figure.origin === "adjusted") return "Adjusted in chat"
  return `Added from ${figure.gist ?? "a figure"}`
}

/** The board's figures as layer instances, bottom-first, with visibility and opacity from the URL. */
export function boardInstances(
  board: Board,
  off: string[],
  alpha: Record<string, number>,
): LayerInstance[] {
  return board.figures.map((figure) => ({
    ...instanceOfDefinition(figure.entry_id, figure.definition),
    visible: !off.includes(figure.entry_id),
    opacity: alpha[figure.entry_id],
  }))
}

/** The board's layers as panel rows, top-first (the reverse of position order). */
export function buildRows(
  board: Board,
  resolved: ResolvedLayer[],
  notes: Record<string, string> = {},
): LayerRow[] {
  const byId = new Map(resolved.map((r) => [r.instance.id, r]))
  return board.figures
    .map((figure): LayerRow => {
      const r = byId.get(figure.entry_id)
      if (!r) throw new Error(`board entry ${figure.entry_id} has no resolved layer`)
      return {
        entryId: figure.entry_id,
        title: figure.title,
        file: r.instance.source.path,
        origin: originText(figure),
        hidden: !r.instance.visible,
        opacity: r.opacity,
        legend: r.built?.legend ?? null,
        stateText: stateTextOf(r.state),
        layer: r.built,
        instance: r.instance,
        ...(notes[figure.entry_id] ? { note: notes[figure.entry_id] } : {}),
      }
    })
    .reverse()
}
