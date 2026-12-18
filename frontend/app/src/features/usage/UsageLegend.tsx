import { Swatch } from "@/components/ui/swatch"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { useIsDark } from "@/lib/theme"
import { useMoney } from "@/lib/stores/auth"
import { formatQuantity, meterColor, meterLabel, METERS, type MeterTotal } from "./meters"

/** One swatch per meter with its label, amount and quantity, in the chart's stacking order. */
export function UsageLegend({ meters }: { meters: readonly MeterTotal[] }) {
  const money = useMoney()
  const theme = chartTheme(useIsDark())
  return (
    <ul className="flex flex-wrap gap-x-3.5 gap-y-1 text-xs">
      {METERS.map((meter) => meters.find((m) => m.meter === meter))
        .filter((m): m is MeterTotal => m !== undefined)
        .map((m) => (
          <li key={m.meter} className="flex items-center gap-1.25 tabular-nums">
            <Swatch color={meterColor(m.meter, theme)} />
            <span>{meterLabel(m.meter)}</span>
            <span className="text-muted-foreground">
              {money(m.amount)} · {formatQuantity(m.quantity, m.unit)}
            </span>
          </li>
        ))}
    </ul>
  )
}
