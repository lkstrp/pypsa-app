import type { EChartsOption } from "@/components/chart"
import { categoryAxisChrome, tooltipCard } from "@/features/charts"
import type { ChartPalette } from "@/lib/chart-style"
import type { DailyUsage } from "@/lib/api/types"
import { formatMoney } from "@/lib/format"
import { METERS, meterColor, meterLabel } from "./meters"

function daysIn(month: string): number {
  const [year, m] = month.split("-").map(Number)
  return new Date(Date.UTC(year, m, 0)).getUTCDate()
}

/** One stacked bar per day of `month`, a series per meter that has spend, the tooltip in money. Pure. */
export function dailyUsageOption(
  daily: DailyUsage[],
  month: string,
  currency: string,
  palette: ChartPalette,
): EChartsOption {
  const count = daysIn(month)
  const days = Array.from({ length: count }, (_, i) => String(i + 1))
  const series = METERS.filter((meter) => daily.some((d) => d.meter === meter)).map((meter) => {
    const data = new Array<number>(count).fill(0)
    for (const d of daily) {
      if (d.meter !== meter) continue
      const index = Number(d.day.slice(8, 10)) - 1
      if (index >= 0 && index < count) data[index] += d.amount
    }
    return {
      type: "bar" as const,
      name: meterLabel(meter),
      stack: "spend",
      barCategoryGap: "30%",
      data,
      itemStyle: { color: meterColor(meter, palette.style.colors), borderRadius: 1 },
    }
  })
  const money = (micros: number) => formatMoney(micros, currency)
  return {
    backgroundColor: palette.style.colors.none,
    grid: { left: 8, right: 8, top: 12, bottom: 4, containLabel: true },
    tooltip: {
      ...tooltipCard(palette.style),
      trigger: "axis",
      valueFormatter: (value) => money(Number(value)),
    },
    xAxis: {
      type: "category",
      data: days,
      ...categoryAxisChrome(palette.style),
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { ...categoryAxisChrome(palette.style).axisLabel, interval: 3 },
    },
    // The boards draw bars only: no ticks, gridlines or baseline; the tooltip carries the amounts.
    yAxis: { type: "value", show: false },
    series,
  }
}
