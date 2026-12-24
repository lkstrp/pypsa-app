import { cva } from "class-variance-authority"

export const cardVariants = cva(
  "group/card flex flex-col gap-(--card-spacing) py-(--card-spacing) text-sm text-card-foreground [--card-spacing:--spacing(4)] has-data-[slot=card-footer]:pb-0 has-[>img:first-child]:pt-0 data-[size=sm]:[--card-spacing:--spacing(3)] data-[size=sm]:has-data-[slot=card-footer]:pb-0 *:[img:first-child]:rounded-t-xl *:[img:last-child]:rounded-b-xl",
  {
    variants: {
      variant: {
        default: "overflow-hidden rounded-2xl bg-card ring-1 ring-foreground/10",
        stat: "overflow-hidden rounded-(--radius-surface) bg-card ring-1 ring-foreground/10",
        list: "gap-0 overflow-hidden rounded-(--radius-surface) border bg-card py-0",
        settings: "gap-0 rounded-(--radius-surface) bg-card py-0 shadow-pane *:not-first:border-t",
        outline: "gap-0 rounded-lg border py-0",
        embed: "gap-0 rounded-lg border border-border bg-card py-0",
        well: "gap-0 rounded-md bg-muted py-0",
        tile: "gap-0 rounded-md border bg-card py-0",
        slot: "gap-0 rounded-t-md bg-muted/40 py-0",
        code: "gap-0 rounded-md border bg-surface-low py-0",
        log: "gap-0 border-t bg-surface-low py-0",
        fault: "gap-0 rounded-md bg-destructive/5 py-0",
        band: "gap-0 overflow-hidden border-y bg-muted/20 py-0",
        footer: "flex-row items-center gap-2 rounded-b-lg border-t bg-muted/50 px-2.5 py-2 text-xs",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
)
