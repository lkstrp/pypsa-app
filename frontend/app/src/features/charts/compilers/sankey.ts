/**
 * Sankeys: nodes coloured by their dimension, links by carrier, labelled by display name. A
 * source's label sits right of its node and a sink's left of it, both inside the diagram, each
 * fitted to the room before the next column: the name wrapped over two or three lines, the amount
 * on a row of its own.
 */
import type { SankeySeriesOption } from "echarts"
import { clampHeight } from "./axes"
import { formatQuantity } from "@/lib/chart-style"
import { stackedAmountLabel, wrapLabel } from "./labels"
import { SANKEY_SERIES_ID, sankeyReturnsHook } from "./sankey-returns"
import { applyTheme, textStyle } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, CompileOptions, PayloadOf } from "./types"

const NODE_GAP = 12
const NODE_WIDTH = 12
const MARGIN = 28
/** The room beside the diagram: every label sits inside it, so the sides need only a sliver. */
const SIDE = 12
/** Between a label and the next column's nodes. */
const LABEL_GAP = 6
/** Under this room a label keeps one clipped line: a few letters a line name nothing. */
const LABEL_MIN = 48
/** Under this room a name may take a third line. */
const THREE_LINES = 96
const BASE_HEIGHT = 300
const PER_NODE = 12
const FREE_NODES = 10

/** Room a return's lane takes under the diagram, its pipe, the gap and a little air. */
const LANE_ROOM = 22

const NAME_CHARS = 28

/** A long name cut with an ellipsis, so the amount after it always shows. */
const clipName = (name: string): string =>
  name.length > NAME_CHARS ? `${name.slice(0, NAME_CHARS - 1)}…` : name

type Link = { source: string; target: string }

/**
 * Each node's column before `nodeAlign: "justify"` moves the sinks to the last: the longest path
 * reaching it through `links`, which is where ECharts puts it. null when the links are not a DAG.
 */
function sankeyDepths(links: Link[]): Map<string, number> | null {
  const next = new Map<string, string[]>()
  const pending = new Map<string, number>()
  for (const { source, target } of links) {
    const out = next.get(source)
    if (out) out.push(target)
    else next.set(source, [target])
    pending.set(target, (pending.get(target) ?? 0) + 1)
    if (!pending.has(source)) pending.set(source, 0)
  }
  const depth = new Map<string, number>()
  const order = [...pending].filter(([, waiting]) => waiting === 0).map(([name]) => name)
  for (let i = 0; i < order.length; i++) {
    const here = depth.get(order[i]) ?? 0
    for (const target of next.get(order[i]) ?? []) {
      depth.set(target, Math.max(depth.get(target) ?? 0, here + 1))
      const waiting = (pending.get(target) ?? 0) - 1
      pending.set(target, waiting)
      if (waiting === 0) order.push(target)
    }
  }
  return order.length === pending.size ? depth : null
}

/** The columns a sankey lays its nodes on: one more than the longest path, 0 when not a DAG. */
export function sankeyColumns(links: Link[]): number {
  const depth = sankeyDepths(links)
  return depth ? Math.max(0, ...depth.values()) + 1 : 0
}

/** Display names, with the nodes that would letter alike given their own raw names back. */
function distinctNames(named: Map<string, string>): Map<string, string> {
  const count = new Map<string, number>()
  for (const shown of named.values()) count.set(shown, (count.get(shown) ?? 0) + 1)
  return new Map(
    [...named].map(([name, shown]) => [
      name,
      (count.get(shown) ?? 0) > 1 ? name.charAt(0).toUpperCase() + name.slice(1) : shown,
    ]),
  )
}

/** A node's display name: its carrier's, or its own name with the carrier's display name in it (`battery net charge`, `back to AC`). */
export function nodeDisplayName(name: string, id: string, nameFor: (id: string) => string): string {
  if (name === id) return nameFor(id)
  return name.includes(id) ? name.replace(id, nameFor(id)) : name
}

export function compileSankey(payload: PayloadOf<"sankey">, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const { palette } = options
  const { style } = palette
  const display = distinctNames(
    new Map(
      data.nodes.map((node) => [
        node.name,
        nodeDisplayName(node.name, node.id, (id) => palette.nameFor(id, node.dimension)),
      ]),
    ),
  )
  const nameOf = (name: string) => display.get(name) ?? name
  const via = new Map(
    data.nodes
      .filter((node) => (node.members ?? []).length > 0)
      .map((node) => [
        node.name,
        (node.members ?? [])
          .map((member) => display.get(member) ?? palette.nameFor(member, "carrier"))
          .join(", "),
      ]),
  )
  // A sink's label goes left of its node, so no label needs room past the last column.
  const sinks = new Set(data.nodes.map((node) => node.name))
  for (const link of data.links) sinks.delete(link.source)
  const depth = sankeyDepths(data.links)
  const columns = depth ? Math.max(0, ...depth.values()) + 1 : 0
  const pitch =
    columns > 1 ? (options.width - 2 * SIDE - NODE_WIDTH) / (columns - 1) : Number.POSITIVE_INFINITY
  const room = Math.floor(pitch - NODE_WIDTH - LABEL_GAP)
  const fitted = Number.isFinite(room) && room >= LABEL_MIN
  const shapeTo = (width: number) =>
    width >= LABEL_MIN
      ? (name: string) => wrapLabel(name, width, width < THREE_LINES ? 3 : 2, style.font.text)
      : clipName
  const shape = fitted ? shapeTo(room) : clipName
  // The last gap holds the sinks' labels facing left and the column before's facing right, so each gets half.
  const half = Math.floor((room - LABEL_GAP) / 2)
  const halved = (name: string) => fitted && (sinks.has(name) || depth?.get(name) === columns - 2)
  const returns = data.returns ?? []
  // A node's value counts the returns too, so a pipe fits in the free band of its face.
  const through = new Map<string, { into: number; out: number }>()
  for (const link of [...data.links, ...returns]) {
    const out = through.get(link.source) ?? { into: 0, out: 0 }
    through.set(link.source, { ...out, out: out.out + link.value })
    const into = through.get(link.target) ?? { into: 0, out: 0 }
    through.set(link.target, { ...into, into: into.into + link.value })
  }
  const series: SankeySeriesOption = {
    type: "sankey",
    id: SANKEY_SERIES_ID,
    left: SIDE,
    right: SIDE,
    top: MARGIN,
    bottom: MARGIN,
    nodeAlign: "justify",
    nodeWidth: NODE_WIDTH,
    nodeGap: NODE_GAP,
    draggable: false,
    data: data.nodes.map((node) => ({
      name: node.name,
      label: {
        ...(sinks.has(node.name) && { position: "left" as const }),
        ...(halved(node.name) && {
          width: Math.max(half, 1),
          formatter: stackedAmountLabel(nameOf, unit, shapeTo(half)),
        }),
      },
      ...(returns.length > 0 && through.has(node.name)
        ? {
            value: Math.max(through.get(node.name)!.into, through.get(node.name)!.out),
          }
        : {}),
      itemStyle: {
        color: palette.colorFor(node.id, node.dimension),
        borderColor: style.colors.ink,
        borderWidth: style.ink.mark,
        borderRadius: style.ink.radius,
      },
    })),
    links: data.links.map((link) => ({
      source: link.source,
      target: link.target,
      value: link.value,
      lineStyle: { color: palette.colorFor(link.carrier, "carrier") },
    })),
    lineStyle: { curveness: style.marks.sankey.curveness, opacity: style.marks.sankey.opacity },
    labelLayout: { hideOverlap: true },
    label: {
      ...textStyle(style),
      textBorderColor: style.colors.surface,
      textBorderWidth: style.ink.halo,
      lineHeight: style.marks.sankey.lineHeight,
      formatter: stackedAmountLabel(nameOf, unit, shape),
      ...(fitted && { width: room, overflow: "truncate" as const }),
      rich: {
        amount: textStyle(style, style.font.amount, style.colors.muted),
      },
    },
    emphasis: {
      focus: "adjacency",
      // A clipped name gets a hover card that letters it whole. A fitted label has none: the hover
      // state cannot drop the label's width, so the card would span the column pitch (the whole
      // diagram with two columns), and the tooltip names the node in full.
      ...(!fitted && {
        label: {
          formatter: stackedAmountLabel(nameOf, unit),
          backgroundColor: style.colors.surface,
          borderColor: style.colors.ink,
          borderWidth: style.marks.sankey.border,
          padding: style.marks.sankey.padding,
        },
      }),
    },
  }
  const option = applyTheme(
    {
      tooltip: itemTooltip((p) => {
        // ECharts names an edge `source > target`.
        const who =
          p.dataType === "edge" ? p.name.split(" > ").map(nameOf).join(" → ") : nameOf(p.name)
        const through = p.dataType === "edge" ? undefined : via.get(p.name)
        const line = `${escapeHtml(who)} ${formatValue(numberAt(p, 0), unit)}`
        return through ? `${line}<br>${escapeHtml(`via ${through}`)}` : line
      }, style),
      series,
    },
    style,
  )
  return {
    option,
    height:
      options.height ??
      clampHeight(
        BASE_HEIGHT +
          PER_NODE * Math.max(0, data.nodes.length - FREE_NODES) +
          LANE_ROOM * returns.length,
      ),
    ...(returns.length > 0
      ? {
          afterRender: sankeyReturnsHook(returns, palette, (value) => formatQuantity(value, unit)),
        }
      : {}),
  }
}
