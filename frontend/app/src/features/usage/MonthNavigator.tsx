import type { ReactNode } from "react"
import { ChevronLeft, ChevronRight } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { currentUtcMonth } from "./month"

function shift(month: string, delta: number): string {
  const [year, m] = month.split("-").map(Number)
  const index = year * 12 + (m - 1) + delta
  return `${Math.floor(index / 12)}-${String((index % 12) + 1).padStart(2, "0")}`
}

const label = (month: string) =>
  new Date(month).toLocaleDateString("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  })

/** Previous and next over calendar months (UTC). */
export function MonthNavigator({
  month,
  firstMonth,
  onChange,
  total,
}: {
  month: string
  firstMonth: string | null
  onChange: (month: string) => void
  total?: ReactNode
}) {
  const current = currentUtcMonth()
  const floor = firstMonth ?? current
  return (
    <div className="flex items-center gap-1">
      <IconButton
        label="Previous month"
        disabled={month <= floor}
        onClick={() => onChange(shift(month, -1))}
      >
        <ChevronLeft />
      </IconButton>
      <span className="min-w-28 text-center text-sm font-semibold">{label(month)}</span>
      <IconButton
        label="Next month"
        disabled={month >= current}
        onClick={() => onChange(shift(month, 1))}
      >
        <ChevronRight />
      </IconButton>
      {total !== undefined && (
        <span className="ml-auto text-dialog font-semibold tabular-nums">{total}</span>
      )}
    </div>
  )
}
