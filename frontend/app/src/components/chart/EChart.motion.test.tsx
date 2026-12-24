import { act, render, waitFor } from "@testing-library/react"
import type { ECharts } from "echarts"
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest"
import { EChart, type EChartsOption } from "./EChart"
import { loadEcharts } from "./load-echarts"

// The real library on its SVG renderer, jsdom has no canvas.
vi.mock("echarts", async (importOriginal) => {
  const real = await importOriginal<typeof import("echarts")>()
  return { ...real, init: (el: HTMLElement) => real.init(el, null, { renderer: "svg" }) }
})

const bars = (values: number[]): EChartsOption => ({
  legend: {},
  xAxis: { type: "value", max: 100 },
  yAxis: { type: "category", data: values.map((_, i) => `c${i}`) },
  series: [
    { name: "s", type: "bar", stack: "x", label: { show: true }, data: values },
    { name: "t", type: "bar", stack: "x", data: values.map(() => 5) },
  ],
})

const treemap = (values: number[]): EChartsOption => ({
  series: [{ type: "treemap", data: values.map((value, i) => ({ name: `c${i}`, value })) }],
})

/** The running animations of the rects, their groups and labels. */
const animators = (chart: ECharts) => {
  const out: { _maxTime: number }[] = []
  chart.getZr().storage.traverse((el) => {
    for (const e of [el, el.getTextContent()])
      out.push(...((e?.animators ?? []) as unknown as typeof out))
  })
  return out
}
const moving = (chart: ECharts) => animators(chart).length

describe("EChart motion on the real library", () => {
  let height = 200
  let resized: () => void = () => {}

  // The first import of the full build outlasts a `waitFor`.
  beforeAll(async () => void (await loadEcharts()), 30_000)
  beforeEach(() => {
    height = 200
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(400)
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => height)
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(cb: () => void) {
          resized = cb
        }
        observe() {}
        disconnect() {}
      },
    )
  })
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  async function painted(option = bars([20, 20])) {
    let chart: ECharts | null = null
    const onInit = (c: ECharts | null) => {
      if (c) chart = c
    }
    const view = render(<EChart dataKey="a" option={option} onInit={onInit} />)
    await waitFor(() => expect(chart?.getOption()?.series).toBeTruthy())
    return { chart: chart!, ...view }
  }

  it("keeps the tween of a data update that also changes the height", async () => {
    const { chart, rerender } = await painted()

    height = 260
    rerender(<EChart dataKey="b" option={bars([80, 80, 80])} />)
    act(() => resized())

    expect(chart.getHeight()).toBe(260)
    expect(moving(chart)).toBeGreaterThan(0)
  })

  it("follows a container resize without a data update", async () => {
    const { chart } = await painted()
    height = 260
    act(() => resized())
    expect(chart.getHeight()).toBe(260)
  })

  it("snaps the first paint and still animates a legend toggle after it", async () => {
    const { chart } = await painted()
    expect(moving(chart)).toBe(0)

    chart.dispatchAction({ type: "legendToggleSelect", name: "s" })

    expect(moving(chart)).toBeGreaterThan(0)
  })

  it("tweens a treemap over the shared duration, not its own default", async () => {
    const { chart, rerender } = await painted(treemap([1, 2, 3]))
    expect(moving(chart)).toBe(0)

    rerender(<EChart dataKey="b" option={treemap([3, 1, 1])} />)

    expect(new Set(animators(chart).map((a) => a._maxTime))).toEqual(new Set([700]))
  })

  it("snaps a treemap under reduced motion", async () => {
    vi.stubGlobal("matchMedia", () => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    const { chart, rerender } = await painted(treemap([1, 2, 3]))
    rerender(<EChart dataKey="b" option={treemap([3, 1, 1])} />)
    expect(moving(chart)).toBe(0)
  })

  it("snaps a legend toggle once reduced motion is switched on with the chart open", async () => {
    let matches = false
    const listeners = new Set<() => void>()
    vi.stubGlobal("matchMedia", () => ({
      matches,
      addEventListener: (_type: string, cb: () => void) => listeners.add(cb),
      removeEventListener: (_type: string, cb: () => void) => listeners.delete(cb),
    }))
    const { chart } = await painted()
    matches = true
    act(() => listeners.forEach((cb) => cb()))

    chart.dispatchAction({ type: "legendToggleSelect", name: "s" })

    expect(moving(chart)).toBe(0)
  })

  it("animates again, without a label fade, once reduced motion is switched off", async () => {
    let matches = true
    const listeners = new Set<() => void>()
    vi.stubGlobal("matchMedia", () => ({
      matches,
      addEventListener: (_type: string, cb: () => void) => listeners.add(cb),
      removeEventListener: (_type: string, cb: () => void) => listeners.delete(cb),
    }))
    const { chart } = await painted()
    matches = false
    act(() => listeners.forEach((cb) => cb()))
    expect(moving(chart)).toBe(0)

    chart.dispatchAction({ type: "legendToggleSelect", name: "s" })

    expect(moving(chart)).toBeGreaterThan(0)
  })

  it.each([
    ["tweens a line of a year of hours", 8760, true],
    ["snaps a line past the limit", 10_001, false],
  ])("%s", async (_name, points, tweens) => {
    const line = (offset: number): EChartsOption => ({
      xAxis: { type: "value" },
      yAxis: { type: "value", max: 20 },
      series: [
        {
          type: "line",
          showSymbol: false,
          data: Array.from({ length: points }, (_, i) => [i, (i % 7) + offset]),
        },
      ],
    })
    const { chart, rerender } = await painted(line(0))
    expect(moving(chart)).toBe(0)

    rerender(<EChart dataKey="b" option={line(5)} />)

    expect(moving(chart) > 0).toBe(tweens)
  })

  it("snaps a legend toggle under reduced motion", async () => {
    vi.stubGlobal("matchMedia", () => ({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    const { chart } = await painted()
    chart.dispatchAction({ type: "legendToggleSelect", name: "s" })
    expect(moving(chart)).toBe(0)
  })
})
