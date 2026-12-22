import type { CSSProperties } from "react"

import { cn } from "@/lib/utils"

const SWATCH = {
  legend: "shrink-0 bg-(--swatch) size-1.75 rounded-xs",
  carrier: "shrink-0 bg-(--swatch) size-2.5 border border-foreground/10",
  ramp: "h-2 w-full rounded-full border border-border bg-(image:--ramp)",
  layer: "shrink-0 bg-(--swatch) size-2.5 rounded-sm",
  "layer-ramp": "h-2 w-full rounded-sm bg-(image:--ramp)",
}

/** A legend square in `color`, a 10px bordered one for `carrier`, a full-width gradient bar for `ramp`; `layer` and `layer-ramp` are their borderless, rounded map-layer twins. */
function Swatch({
  color,
  variant = "legend",
  className,
  ...props
}: Omit<React.ComponentProps<"span">, "color"> & {
  color: string
  variant?: keyof typeof SWATCH
}) {
  return (
    <span
      aria-hidden
      data-slot="swatch"
      className={cn(SWATCH[variant], className)}
      style={
        {
          [variant === "ramp" || variant === "layer-ramp" ? "--ramp" : "--swatch"]: color,
        } as CSSProperties
      }
      {...props}
    />
  )
}

export { Swatch }
