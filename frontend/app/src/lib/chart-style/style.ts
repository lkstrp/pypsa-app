/** The one object that decides how a chart looks: fonts, ink chrome, colours and per-form mark values. */
import { chartTheme, type ChartTheme } from "@/lib/registry/chart-tokens"
import type { Rgb, Rgba } from "./rgb"

/** Stroke width in px of an ink mark, shared by the chart ink and the map marks. */
const MARK_STROKE_PX = 1.15

/** The chart face, single-quoted because the SSR gallery writes it into a double-quoted SVG attribute. */
const CHART_FONT = "'IBM Plex Sans', 'Helvetica Neue', Helvetica, Arial, sans-serif"

/** One OpenStreetMap context line: its stroke, an optional casing, dash and draw-over flag. */
interface OsmLine {
  role: "river" | "trunk" | "motorway" | "rail" | "coast" | "stateBorder" | "countryBorder"
  token: keyof ChartTheme["map"]
  width: number
  casing?: number
  dash?: number[]
  over?: boolean
}

/** The values map marks draw from, in px, opacity fractions and RGB bytes. */
export interface MapStyle {
  strokePx: number
  pointMinRadiusPx: number
  pieMinRadiusPx: number
  pieMaxRadiusPx: number
  glyph: { maxRadiusPx: number; maxWidthPx: number; maxArrowPx: number }
  polygonOpacity: number
  gridOpacity: number
  dimAlpha: number
  choroplethBorderPx: number
  pointMaxRadiusPx: number
  /** The edge drawn around a mark. */
  outline: Rgb
  /** The fallback for a colour nothing parses and a value nothing maps. */
  neutral: Rgb
  /** The theme's ink for dots, mono glyphs and the selection ring. */
  foreground: Rgb
  clear: Rgba
  branch: { line: string; transformer: string; link: string }
}

export interface ChartStyle {
  isDark: boolean
  /** Font sizes in px, the face, and the emphasis and regular weights. */
  font: {
    family: string
    text: number
    amount: number
    credit: number
    emphasis: number
    regular: number
  }
  /** The ink chrome: stroke widths and lengths in px, the corner radius, and the stack fill opacity. */
  ink: {
    outline: number
    mark: number
    seam: number
    edge: number
    radius: number
    halo: number
    stackOpacity: number
    tick: number
    groundInk: number
    groundCore: number
    hairline: number
  }
  colors: ChartTheme & { none: string; light: string; dark: string; black: string }
  /** Per chart form, the literal values its marks draw with. */
  marks: {
    legend: { item: number; gap: number; padding: number; iconGap: number; border: number }
    tooltip: { border: number; padding: [number, number] }
    axes: { lineHeight: number }
    bar: { diamondSymbol: number; plainSymbol: number; borderRadius: number }
    line: { fillerAlpha: number; repeatShade: number; slider: number }
    durationMarks: { dash: "dashed"; anchorSymbol: number }
    referenceLines: { dash: "dashed"; labelInkMix: number }
    compare: { dot: number; barMaxWidth: number; borderRadius: number }
    sankey: {
      curveness: number
      opacity: number
      lineHeight: number
      border: number
      padding: [number, number]
    }
    sankeyReturns: {
      casing: number
      casingOpacity: number
      tint: number
      captionHalo: number
      blur: number
      crown: number
      minWidth: number
    }
    treemap: {
      leafRadius: number
      groupRadius: number
      groupWash: number
      gapOuter: number
      gapInner: number
      leafGap: number
      border: number
      labelDark: string
      labelLight: string
    }
    graph: {
      symbols: Record<"bus" | "link" | "generator" | "storage", { symbol: string; size: number }>
      border: number
      shadowBlur: number
      busFont: number
      curveness: number
      opacity: number
      emphasisWidth: number
      tint: number
      labelFlip: number
    }
    sectors: { fill: number; stroke: number; labelHalo: number; line: number; labelZoom: number }
    osm: {
      lines: readonly OsmLine[]
      border: number
      textBorder: number
      creditOpacity: number
      casingOpacity: number
      itemWidth: number
      landBorder: number
      flatBorder: number
    }
    geometry: { point: number; denseRim: number; opacity: number }
  }
  map: MapStyle
}

function build(isDark: boolean): ChartStyle {
  const style: ChartStyle = {
    isDark,
    font: { family: CHART_FONT, text: 11, amount: 9.5, credit: 8.5, emphasis: 500, regular: 400 },
    ink: {
      outline: 1.4,
      mark: MARK_STROKE_PX,
      seam: 0.86,
      edge: 1.5,
      radius: 2,
      halo: 2.5,
      stackOpacity: 0.88,
      tick: 3.6,
      groundInk: 6,
      groundCore: 3.4,
      hairline: 0.5,
    },
    colors: {
      ...chartTheme(isDark),
      none: "transparent",
      light: "#ffffff",
      dark: chartTheme(true).surface,
      black: "#000000",
    },
    marks: {
      legend: { item: 10, gap: 12, padding: 5, iconGap: 5, border: 1 },
      tooltip: { border: 1, padding: [6, 9] },
      axes: { lineHeight: 14 },
      bar: { diamondSymbol: 10, plainSymbol: 1, borderRadius: 0 },
      line: { fillerAlpha: 0.25, repeatShade: 0.4, slider: 24 },
      durationMarks: { dash: "dashed", anchorSymbol: 0 },
      referenceLines: { dash: "dashed", labelInkMix: 0.55 },
      compare: { dot: 12, barMaxWidth: 40, borderRadius: 0 },
      sankey: { curveness: 0.5, opacity: 0.55, lineHeight: 13, border: 1, padding: [2, 5] },
      sankeyReturns: {
        casing: 1,
        casingOpacity: 0.86,
        tint: 0.45,
        captionHalo: 3,
        blur: 0.1,
        crown: 0.75,
        minWidth: 2,
      },
      treemap: {
        leafRadius: 3,
        groupRadius: 5,
        groupWash: 0.8,
        gapOuter: 3,
        gapInner: 1,
        leafGap: 0,
        border: 0,
        labelDark: "#0b0b0b",
        labelLight: "#ffffff",
      },
      graph: {
        symbols: {
          bus: { symbol: "circle", size: 22 },
          link: { symbol: "diamond", size: 14 },
          generator: { symbol: "triangle", size: 12 },
          storage: { symbol: "roundRect", size: 12 },
        },
        border: 2,
        shadowBlur: 2,
        busFont: 12,
        curveness: 0.25,
        opacity: 0.45,
        emphasisWidth: 3,
        tint: 0.4,
        labelFlip: 0.8,
      },
      sectors: { fill: 0.09, stroke: 0.45, labelHalo: 3, line: 1, labelZoom: 1.5 },
      osm: {
        lines: [
          { role: "river", token: "river", width: 0.9 },
          { role: "trunk", token: "trunk", width: 0.7, casing: 1.6 },
          { role: "motorway", token: "motorway", width: 1.1, casing: 2.4 },
          { role: "rail", token: "rail", width: 0.6, dash: [3, 2] },
          { role: "coast", token: "coast", width: 0.6, over: true },
          { role: "stateBorder", token: "border", width: 0.6, over: true },
          { role: "countryBorder", token: "border", width: 0.9, over: true },
        ],
        border: 1,
        textBorder: 2.5,
        creditOpacity: 0.6,
        casingOpacity: 0.8,
        itemWidth: 14,
        landBorder: 0.5,
        flatBorder: 0,
      },
      geometry: { point: 8, denseRim: 0.5, opacity: 0.9 },
    },
    map: {
      strokePx: MARK_STROKE_PX,
      pointMinRadiusPx: 3,
      pieMinRadiusPx: 6,
      pieMaxRadiusPx: 28,
      glyph: { maxRadiusPx: 36, maxWidthPx: 8, maxArrowPx: 24 },
      polygonOpacity: 0.75,
      gridOpacity: 0.8,
      dimAlpha: 0.35,
      choroplethBorderPx: 0.5,
      pointMaxRadiusPx: 16,
      outline: [255, 255, 255],
      neutral: [128, 128, 128],
      foreground: isDark ? [245, 245, 245] : [10, 10, 10],
      clear: [0, 0, 0, 0],
      branch: { line: "rosybrown", transformer: "orange", link: "darkseagreen" },
    },
  }
  return Object.freeze(style)
}

const STYLES = { light: build(false), dark: build(true) }

/** The one frozen style object for a scheme. */
export function chartStyle(isDark: boolean): ChartStyle {
  return isDark ? STYLES.dark : STYLES.light
}
