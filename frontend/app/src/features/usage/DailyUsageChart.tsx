import { useMemo } from "react"
import { EChart } from "@/components/chart"
import { chartPalette } from "@/lib/chart-style"
import type { DailyUsage } from "@/lib/api/types"
import { useIsDark } from "@/lib/theme"
import { cn } from "@/lib/utils"
import { dailyUsageOption } from "./daily-option"

const NO_PAYLOAD = { carriers: {}, networks: [] }

/** The month's daily spend as bars stacked by meter. */
export function DailyUsageChart({
  daily,
  month,
  currency,
  className,
}: {
  daily: DailyUsage[]
  month: string
  currency: string
  className?: string
}) {
  const isDark = useIsDark()
  const option = useMemo(
    () => dailyUsageOption(daily, month, currency, chartPalette(NO_PAYLOAD, isDark)),
    [daily, month, currency, isDark],
  )
  return (
    <div className={cn("h-48 w-full", className)}>
      <EChart dataKey={daily} option={option} />
    </div>
  )
}
