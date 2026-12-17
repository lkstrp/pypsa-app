import { describe, expect, it } from "vitest"
import { carrierColor, carrierName } from "@/lib/registry/carriers"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { formatQuantity } from "@/lib/chart-style"
import { compileChart } from "./index"
import type { ChartRenderResponse } from "@/lib/api/types"
import { wrapLabel } from "./labels"
import { sankeyColumns } from "./sankey"
import { compileOptions, fixture, one, seriesOf, WIDTH } from "@/test/fixtures/charts/test-fixtures"

describe("compileSankey", () => {
  const payload = fixture("sankey.sankey")

  it("colours nodes by their dimension and links by carrier, labelled by display name", () => {
    const { option, height } = compileChart(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    if (series.type !== "sankey") throw new Error("expected a sankey series")
    expect(series).toMatchObject({
      nodeAlign: "justify",
      nodeWidth: 12,
      nodeGap: 12,
      draggable: false,
    })
    const records = payload.carriers ?? {}
    expect(series.data?.map((node) => node.itemStyle?.color)).toEqual([
      carrierColor("wind", records, false),
      carrierColor("AC", records, false),
      carrierColor("AC", records, false),
      carrierColor("battery", records, false),
    ])
    expect(series.links?.[0].lineStyle?.color).toBe(carrierColor("wind", records, false))
    if (payload.data.kind !== "sankey") throw new Error("expected a sankey")
    expect(series.links?.map((link) => link.value)).toEqual(
      payload.data.links.map((link) => link.value),
    )
    const formatter = series.label?.formatter
    expect(typeof formatter === "function").toBe(true)
    expect(series.label?.color).toBe(chartTheme(false).ink)
    const theme = chartTheme(false)
    expect(series.data?.[0].itemStyle).toMatchObject({
      borderColor: theme.ink,
      borderWidth: 1.15,
      borderRadius: 2,
    })
    expect(series.lineStyle).toMatchObject({ opacity: 0.55, curveness: 0.5 })
    expect(series.label).toMatchObject({
      textBorderColor: theme.surface,
      textBorderWidth: 2.5,
      rich: { amount: { fontSize: 9.5, color: theme.muted } },
    })
    expect(series.labelLayout).toEqual({ hideOverlap: true })
    expect(height).toBe(300)
    expect(series.data?.map((node) => node.name)).toEqual([
      "wind",
      "AC",
      "AC load",
      "battery net charge",
    ])
  })

  it("names a node apart from its carrier by its own name, with the carrier's display name in it", () => {
    const { option } = compileChart(payload, compileOptions(payload, true))
    const [series] = seriesOf(option)
    if (series.type !== "sankey") throw new Error("expected a sankey series")
    const formatter = series.label?.formatter
    if (typeof formatter !== "function") throw new Error("expected a label formatter")
    const label = (name: string) =>
      formatter({
        name,
        componentType: "series",
        componentSubType: "sankey",
        componentIndex: 0,
        dataIndex: 0,
        data: {},
        value: 0,
        $vars: [],
      })
    expect(label("wind")).toBe(`${carrierName("wind", payload.carriers ?? {})}\n{amount|0 MWh}`)
    expect(label("battery net charge")).toBe(
      `${carrierName("battery", payload.carriers ?? {})} net charge\n{amount|0 MWh}`,
    )
  })

  it("fits each label to the room before the next column, sinks lettered on their left", () => {
    const { option } = compileChart(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    if (series.type !== "sankey" || payload.data.kind !== "sankey")
      throw new Error("expected a sankey series")
    // wind -> AC -> {AC load, battery net charge}: three columns
    expect(sankeyColumns(payload.data.links)).toBe(3)
    const room = Math.floor((WIDTH - 24 - 12) / 2 - 12 - 6)
    expect(series.label?.width).toBe(room)
    expect(series.label?.overflow).toBe("truncate")
    expect(series.left).toBe(12)
    expect(series.right).toBe(12)
    const left = (series.data ?? []).filter(
      (node) => typeof node === "object" && node.label?.position === "left",
    )
    expect(left.map((node) => (node as { name: string }).name)).toEqual([
      "AC load",
      "battery net charge",
    ])
    // AC faces right into the last gap and the sinks face left into it, so each gets half
    const widths = Object.fromEntries(
      (series.data ?? []).map((node) => {
        const { name, label } = node as { name: string; label?: { width?: number } }
        return [name, label?.width]
      }),
    )
    const half = Math.floor((room - 6) / 2)
    expect(widths).toEqual({
      wind: undefined,
      AC: half,
      "AC load": half,
      "battery net charge": half,
    })
  })

  it("draws a hover card only where the label is clipped, not fitted to a width", () => {
    // A fitted label keeps its width when hovered: a card there would span the column pitch.
    const [fitted] = seriesOf(compileChart(payload, compileOptions(payload, false)).option)
    if (fitted?.type !== "sankey") throw new Error("expected a sankey series")
    expect(fitted.label?.width).toBeGreaterThan(0)
    expect(fitted.emphasis).toEqual({ focus: "adjacency" })
    const narrow = { ...compileOptions(payload, false), width: 120 }
    const [clipped] = seriesOf(compileChart(payload, narrow).option)
    if (clipped?.type !== "sankey") throw new Error("expected a sankey series")
    expect(clipped.label?.width).toBeUndefined()
    expect(clipped.emphasis?.label).toMatchObject({
      backgroundColor: chartTheme(false).surface,
      borderColor: chartTheme(false).ink,
      padding: [2, 5],
    })
  })

  it("wraps a long name over its room, the last line cut with an ellipsis", () => {
    const name = "a very long node name that runs past the slot"
    expect(wrapLabel("short", 80, 2, 11)).toBe("short")
    const lines = wrapLabel(name, 80, 2, 11).split("\n")
    expect(lines).toHaveLength(2)
    expect(lines[1].endsWith("…")).toBe(true)
    expect(wrapLabel(name, 80, 3, 11).split("\n")).toHaveLength(3)
  })

  it("gives nodes that letter alike their raw names, and says what a merged node took in", () => {
    if (payload.data.kind !== "sankey") throw new Error("expected a sankey")
    const clash: ChartRenderResponse = {
      ...payload,
      data: {
        ...payload.data,
        nodes: [
          {
            name: "low voltage",
            dimension: "bus_carrier",
            id: "low voltage",
            members: [],
          },
          {
            name: "electricity distribution grid",
            dimension: "carrier",
            id: "electricity distribution grid",
            members: ["solar rooftop"],
          },
        ],
        links: [
          {
            source: "electricity distribution grid",
            target: "low voltage",
            value: 5,
            carrier: "electricity distribution grid",
          },
        ],
        returns: [],
      },
    }
    const { option } = compileChart(clash, compileOptions(clash, false))
    const [series] = seriesOf(option)
    if (series.type !== "sankey") throw new Error("expected a sankey series")
    const formatter = series.label?.formatter
    if (typeof formatter !== "function") throw new Error("expected a label formatter")
    const label = (name: string) =>
      String(
        formatter({
          name,
          componentType: "series",
          componentSubType: "sankey",
          componentIndex: 0,
          dataIndex: 0,
          data: {},
          value: 5,
          $vars: [],
        }),
      ).split("\n")[0]
    expect(label("low voltage")).toBe("Low voltage")
    expect(label("electricity distribution grid")).toBe("Electricity distribution grid")
    const tooltip = one(option.tooltip, "tooltip")
    if (typeof tooltip.formatter !== "function") throw new Error("expected a tooltip formatter")
    const card = String(
      tooltip.formatter(
        {
          name: "electricity distribution grid",
          dataType: "node",
          value: 5,
        } as never,
        "",
      ),
    )
    expect(card).toContain("via Solar rooftop")
  })

  it("writes the amount as a compact quantity", () => {
    const { option } = compileChart(payload, compileOptions(payload, false))
    const [series] = seriesOf(option)
    if (series.type !== "sankey") throw new Error("expected a sankey series")
    const formatter = series.label?.formatter
    if (typeof formatter !== "function") throw new Error("expected a label formatter")
    const text = formatter({
      name: "wind",
      componentType: "series",
      componentSubType: "sankey",
      componentIndex: 0,
      dataIndex: 0,
      data: {},
      value: 1234567,
      $vars: [],
    })
    const amount = /\{amount\|([^}]*)\}/.exec(String(text))?.[1] ?? ""
    expect(amount).toBe(formatQuantity(1234567, payload.unit))
    expect(amount.length).toBeLessThan(12)
  })

  describe("with returns", () => {
    if (payload.data.kind !== "sankey") throw new Error("expected a sankey")
    const sankey = payload.data
    const looping: ChartRenderResponse = {
      ...payload,
      data: {
        ...sankey,
        returns: [
          { source: "wind", target: "AC", value: 7, carrier: "wind" },
          { source: "AC", target: "wind", value: 3, carrier: "AC" },
        ],
      },
    }

    it("leaves a cycle-free payload without a hook, with the same height", () => {
      const compiled = compileChart(payload, compileOptions(payload, false))
      const empty: ChartRenderResponse = {
        ...payload,
        data: { ...sankey, returns: [] },
      }
      const again = compileChart(empty, compileOptions(empty, false))
      expect(again.afterRender).toBeUndefined()
      expect(again.height).toBe(compiled.height)
      // formatters are fresh closures, so compare the serialisable part
      expect(JSON.stringify(again.option)).toBe(JSON.stringify(compiled.option))
      expect(compiled.afterRender).toBeUndefined()
    })

    it("sets node values over links plus returns, grows the height and sets a hook", () => {
      const base = compileChart(payload, compileOptions(payload, false))
      const compiled = compileChart(looping, compileOptions(looping, false))
      const [series] = seriesOf(compiled.option)
      if (series.type !== "sankey" || payload.data.kind !== "sankey")
        throw new Error("expected a sankey")
      expect(series.id).toBe("sankey")
      const rows = [
        ...payload.data.links,
        ...(looping.data.kind === "sankey" ? (looping.data.returns ?? []) : []),
      ]
      for (const node of series.data ?? []) {
        if (typeof node !== "object" || !("name" in node)) continue
        const into = rows.filter((l) => l.target === node.name).reduce((a, l) => a + l.value, 0)
        const out = rows.filter((l) => l.source === node.name).reduce((a, l) => a + l.value, 0)
        expect(node.value).toBe(Math.max(into, out))
      }
      expect(compiled.height).toBe(base.height + 44)
      expect(compiled.afterRender).toBeTypeOf("function")
    })

    it("adds no height to a fixed one", () => {
      const compiled = compileChart(looping, {
        ...compileOptions(looping, false),
        height: 500,
      })
      expect(compiled.height).toBe(500)
    })
  })
})
