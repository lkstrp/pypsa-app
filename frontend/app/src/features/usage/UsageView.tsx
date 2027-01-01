import type { ReactNode } from "react"
import type { DailyUsage } from "@/lib/api/types"
import { cn } from "@/lib/utils"
import { DailyUsageChart } from "./DailyUsageChart"
import { MonthNavigator } from "./MonthNavigator"
import type { MeterTotal } from "./meters"
import { totalsFromDaily } from "./meters"
import { NoPrices } from "./NoPrices"
import { StatTile } from "./StatTile"
import { UsageLegend } from "./UsageLegend"

/** Chart heights per board, taller on viewports at least 1000px high. */
export const ADMIN_CHART = "h-24 [@media(min-height:1000px)]:h-37.5"
export const SETTINGS_CHART = "h-32.5 [@media(min-height:1000px)]:h-47.5"

/**
 * The usage layout shared by the admin tab and the settings section, with `children` for the table.
 */
export function UsageView({
  month,
  firstMonth,
  onMonthChange,
  total,
  summary,
  tiles,
  daily,
  currency,
  priced,
  legend,
  chartClassName,
  children,
}: {
  month: string
  firstMonth: string | null
  onMonthChange: (month: string) => void
  total?: ReactNode
  summary?: ReactNode
  tiles?: { label: string; value: ReactNode }[]
  daily: DailyUsage[]
  currency: string
  priced: boolean
  /** Per-meter totals for the legend; summed from `daily` when absent. */
  legend?: readonly MeterTotal[]
  chartClassName?: string
  children?: ReactNode
}) {
  return (
    <div className="flex flex-col">
      <MonthNavigator
        month={month}
        firstMonth={firstMonth}
        onChange={onMonthChange}
        total={total}
      />
      {summary && <div className="mt-1.5">{summary}</div>}
      {tiles && (
        <div className="mt-3 mb-4 flex flex-wrap gap-3">
          {tiles.map((t) => (
            <div key={t.label} className="w-55">
              <StatTile label={t.label} value={t.value} />
            </div>
          ))}
        </div>
      )}
      <div className={cn("flex flex-col gap-1.5", !tiles && "mt-3")}>
        {priced ? (
          daily.length > 0 && (
            <>
              <DailyUsageChart
                daily={daily}
                month={month}
                currency={currency}
                className={chartClassName}
              />
              <UsageLegend meters={legend ?? totalsFromDaily(daily)} />
            </>
          )
        ) : (
          <NoPrices />
        )}
      </div>
      <p className="mt-2 text-sm text-muted-foreground">
        Each job of a run counts in full on the day it started (UTC).
      </p>
      {children}
    </div>
  )
}
