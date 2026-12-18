import type { CSSProperties } from "react"

import { cn } from "@/lib/utils"

/** A 7px legend square in `color`, a CSS colour from the chart palette. `carrier` is the 10px hairline-bordered square of a carrier. */
function Swatch({
  color,
  variant = "legend",
  className,
  ...props
}: Omit<React.ComponentProps<"span">, "color"> & {
  color: string
  variant?: "legend" | "carrier"
}) {
  return (
    <span
      aria-hidden
      data-slot="swatch"
      className={cn(
        "shrink-0 bg-(--swatch)",
        variant === "carrier" ? "size-2.5 border border-foreground/10" : "size-1.75 rounded-xs",
        className,
      )}
      style={{ "--swatch": color } as CSSProperties}
      {...props}
    />
  )
}

export { Swatch }
