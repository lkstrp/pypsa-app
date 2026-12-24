import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import {
  formatDate,
  formatDay,
  formatRelative,
  formatRelativeDetailed,
  formatRelativeShort,
} from "@/lib/format"

/** Timestamp with a tooltip pairing the detailed age with the absolute date. */
export function DateTime({
  value,
  variant = "relative",
}: {
  value: string | null | undefined
  variant?: "relative" | "short" | "absolute" | "day"
}) {
  if (!value) return <span>—</span>
  const label =
    variant === "absolute"
      ? formatDate(value)
      : variant === "day"
        ? formatDay(value)
        : variant === "short"
          ? formatRelativeShort(value)
          : formatRelative(value)
  return (
    <Tooltip>
      <TooltipTrigger render={<time dateTime={value}>{label}</time>} />
      <TooltipContent>
        <div className="text-center">
          <div>{formatRelativeDetailed(value)}</div>
          <div>{formatDate(value)}</div>
        </div>
      </TooltipContent>
    </Tooltip>
  )
}
