import { mergeProps } from "@base-ui/react/merge-props"
import { useRender } from "@base-ui/react/use-render"
import { cva, type VariantProps } from "class-variance-authority"

import { cn } from "@/lib/utils"

const FLOAT =
  "border border-border bg-popover text-popover-foreground shadow-sm ring-1 ring-foreground/10"

const surfaceVariants = cva("", {
  variants: {
    variant: {
      round: "rounded-lg transition-shadow data-ringed:ring-2 data-ringed:ring-ring",
      edges: "border-y border-transparent data-overflow:border-border",
      thumb: "rounded-sm border object-cover",
      drop: "rounded-sm border-2 border-dashed bg-popover",
      capture: "rounded-sm shadow-capture-dim",
      reference: "rounded-sm bg-muted hover:bg-accent",
      row: "rounded-md hover:bg-accent",
      pill: "rounded-full border bg-card shadow-(--pop-shadow)",
      grip: "rounded-sm bg-input",
      inline: "rounded-sm",
      rail: "border-l",
      rule: "border-b",
      float: `rounded-lg ${FLOAT}`,
      "float-pill": `rounded-full p-1 ${FLOAT}`,
      actions: "flex items-center rounded-lg bg-card p-0.5 shadow-pane",
      hit: "rounded-md hover:bg-muted",
      mark: "rounded-lg bg-muted",
    },
  },
})

/** The looks no other `ui/` component carries: one variant per look, on any element via `render`. */
function Surface({
  className,
  variant,
  render,
  ...props
}: useRender.ComponentProps<"div"> & VariantProps<typeof surfaceVariants>) {
  return useRender({
    defaultTagName: "div",
    props: mergeProps<"div">({ className: cn(surfaceVariants({ variant }), className) }, props),
    render,
    state: { slot: "surface", variant },
  })
}

export { Surface }
