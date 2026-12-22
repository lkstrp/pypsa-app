/** Cost treemaps: sectors with their carriers inside, sized by value; revenues (negative values) get a panel of their own below. */
import type { TitleComponentOption, TreemapSeriesOption } from "echarts"
import { inkOn, mix } from "@/lib/registry/colour"
import type { ChartPalette } from "@/lib/chart-style"
import { clampHeight, GRID_LEFT } from "./axes"
import { cellLabel, headerLabel } from "./labels"
import { applyTheme, groundStyle, textStyle, titleStyle } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, CompileOptions, PayloadOf } from "./types"

type TreeNode = PayloadOf<"tree">["data"]["root"]
type TreemapSeriesNodeItemOption = NonNullable<TreemapSeriesOption["data"]>[number]

const BASE_HEIGHT = 340
const PER_LEAF = 3
/** The revenues panel scales with the revenues against the costs, within these bounds. */
const REVENUES_MIN = 110
const REVENUES_MAX = 220
/** A cell under this share of its panel is drawn without a label: it has no room. */
const LABEL_SHARE = 0.025
/** The name the source gives what it summed from small members or groups. */
const OTHER = "Other"
const HEADER_PX = 20
const TITLE_PX = 28
const GAP_PX = 16
/** Kept clear below the last panel so its bottom cells are not cut by the canvas. */
const EDGE_PX = 12
/** Vertical inset of a panel title above its treemap. */
const TITLE_INSET = 8

interface Leaf {
  group: TreeNode
  node: TreeNode
  value: number
}

/** A leaf with a drawable, non-zero value under each group. */
function leaves(root: TreeNode): Leaf[] {
  const out: Leaf[] = []
  for (const group of root.children ?? []) {
    for (const node of group.children ?? []) {
      const value = node.value
      if (typeof value === "number" && Number.isFinite(value) && value !== 0)
        out.push({ group, node, value })
    }
  }
  return out
}

/**
 * One panel: the groups of `leaves` with their members as cells of `|value|`, coloured by
 * dimension, leaf ink on its fill. A lone group is drawn as its bare cells. A cell letters its
 * name and, on a second row, its amount and share; one too small for that has no label.
 */
function panel(
  name: string,
  items: Leaf[],
  palette: ChartPalette,
  nameOf: (name: string) => string,
  unit: string | null | undefined,
  top: number,
  height: number,
): TreemapSeriesOption {
  const { style } = palette
  const mark = style.marks.treemap
  const total = items.reduce((sum, { value }) => sum + Math.abs(value), 0)
  const groups = new Map<
    string,
    TreemapSeriesNodeItemOption & { children: TreemapSeriesNodeItemOption[] }
  >()
  for (const { group, node, value } of items) {
    const color =
      node.name === OTHER
        ? palette.style.colors.sectors.Other
        : palette.colorFor(node.name, node.dimension)
    const ink = inkOn(color, mark.labelDark, mark.labelLight)
    const small = Math.abs(value) < LABEL_SHARE * total
    const leaf: TreemapSeriesNodeItemOption = {
      name: node.name,
      value: Math.abs(value),
      itemStyle: { color },
      ...(small ? { label: { show: false } } : ink && { label: { color: ink } }),
    }
    const existing = groups.get(group.name)
    if (existing) existing.children.push(leaf)
    else
      groups.set(group.name, {
        name: group.name,
        itemStyle: {
          color: mix(
            palette.colorFor(group.name, group.dimension),
            palette.style.colors.surface,
            mark.groupWash,
          ),
        },
        children: [leaf],
      })
  }
  const grouped = groups.size > 1
  const data = grouped ? [...groups.values()] : [...groups.values()][0].children
  const ground = groundStyle(palette.style)
  const rich = {
    amount: {
      fontFamily: style.font.family,
      fontSize: style.font.amount,
      fontWeight: style.font.regular,
    },
    share: {
      fontFamily: style.font.family,
      fontSize: style.font.credit,
      color: palette.style.colors.muted,
    },
  }
  const labelChrome = {
    ...textStyle(palette.style),
    fontWeight: style.font.emphasis,
    rich,
  }
  const leafLevel = {
    upperLabel: { show: false },
    itemStyle: { gapWidth: mark.leafGap, borderWidth: mark.border, borderRadius: mark.leafRadius },
  }
  return {
    type: "treemap",
    name,
    data,
    top,
    height,
    left: GRID_LEFT,
    right: GRID_LEFT,
    roam: false,
    nodeClick: false,
    breadcrumb: { show: false },
    itemStyle: ground,
    label: {
      ...labelChrome,
      show: true,
      position: "insideTopLeft",
      overflow: "truncate",
      formatter: cellLabel(nameOf, unit, total),
    },
    // A group header is drawn on the page ground, so it keeps the style ink.
    upperLabel: {
      ...labelChrome,
      show: true,
      height: HEADER_PX,
      position: "insideLeft",
      overflow: "truncate",
      color: palette.style.colors.ink,
      formatter: headerLabel(nameOf, total),
    },
    // The root has no header: the panel title names it.
    levels: grouped
      ? [
          {
            upperLabel: { show: false },
            itemStyle: {
              gapWidth: mark.gapOuter,
              borderWidth: mark.border,
              borderRadius: mark.groupRadius,
              ...ground,
            },
          },
          {
            itemStyle: {
              gapWidth: mark.gapInner,
              borderWidth: mark.border,
              borderRadius: mark.groupRadius,
              ...ground,
            },
          },
          leafLevel,
        ]
      : [
          {
            upperLabel: { show: false },
            itemStyle: {
              gapWidth: mark.gapInner,
              borderWidth: mark.border,
              borderRadius: mark.groupRadius,
              ...ground,
            },
          },
          leafLevel,
        ],
  }
}

export function compileCostTreemap(payload: PayloadOf<"tree">, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const { palette } = options
  const all = leaves(data.root)
  if (all.length === 0) throw new Error("every value is zero; nothing to draw")
  const costs = all.filter((leaf) => leaf.value > 0)
  const revenues = all.filter((leaf) => leaf.value < 0)
  const display = new Map<string, string>()
  for (const { group, node } of all) {
    display.set(group.name, palette.nameFor(group.name, group.dimension))
    display.set(node.name, palette.nameFor(node.name, node.dimension))
  }
  const nameOf = (name: string) => display.get(name) ?? name
  const costsWanted = BASE_HEIGHT + PER_LEAF * costs.length
  const sumOf = (items: Leaf[]) => items.reduce((sum, { value }) => sum + Math.abs(value), 0)
  const costTotal = sumOf(costs)
  const revenuesWanted = Math.round(
    Math.min(
      REVENUES_MAX,
      Math.max(
        REVENUES_MIN,
        costTotal > 0 ? (costsWanted * sumOf(revenues)) / costTotal : REVENUES_MAX,
      ),
    ),
  )
  const panels = [
    { title: "System cost", items: costs, wanted: costsWanted },
    { title: "Revenues", items: revenues, wanted: revenuesWanted },
  ].filter((entry) => entry.items.length > 0)

  if (panels.length === 1) {
    const [only] = panels
    const height = options.height ?? clampHeight(only.wanted)
    const option = applyTheme(
      {
        tooltip: itemTooltip(
          (p) => `${escapeHtml(nameOf(p.name))} ${formatValue(numberAt(p, 0), unit)}`,
          palette.style,
        ),
        series: panel(
          only.title,
          only.items,
          palette,
          nameOf,
          unit,
          TITLE_INSET,
          height - EDGE_PX - TITLE_INSET,
        ),
      },
      palette.style,
    )
    return { option, height }
  }

  const wantedTotal = panels.reduce((sum, entry) => sum + entry.wanted, 0)
  const height =
    options.height ?? clampHeight(wantedTotal + panels.length * TITLE_PX + GAP_PX + EDGE_PX)
  const scale = (height - EDGE_PX - GAP_PX - panels.length * TITLE_PX) / wantedTotal
  const titles: TitleComponentOption[] = []
  const series: TreemapSeriesOption[] = []
  let top = 0
  panels.forEach((entry, index) => {
    titles.push({
      id: `panel-${index}`,
      text: entry.title,
      left: GRID_LEFT,
      top: top + TITLE_INSET,
      textStyle: titleStyle(palette.style),
    })
    top += TITLE_PX
    const panelHeight = Math.round(entry.wanted * scale)
    series.push(panel(entry.title, entry.items, palette, nameOf, unit, top, panelHeight))
    top += panelHeight + GAP_PX
  })
  const option = applyTheme(
    {
      title: titles,
      tooltip: itemTooltip(
        (p) =>
          `${escapeHtml(`${p.seriesName ?? ""} · ${nameOf(p.name)}`)} ${formatValue(numberAt(p, 0), unit)}`,
        palette.style,
      ),
      series,
    },
    palette.style,
  )
  return { option, height }
}
