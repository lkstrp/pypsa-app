import { cva } from "class-variance-authority"

export const cardVariants = cva(
  "group/card flex flex-col gap-(--card-spacing) py-(--card-spacing) text-sm text-card-foreground [--card-spacing:--spacing(4)] has-data-[slot=card-footer]:pb-0 has-[>img:first-child]:pt-0 data-[size=sm]:[--card-spacing:--spacing(3)] data-[size=sm]:has-data-[slot=card-footer]:pb-0 *:[img:first-child]:rounded-t-xl *:[img:last-child]:rounded-b-xl",
  {
    variants: {
      variant: {
        default: "overflow-hidden rounded-2xl bg-card ring-1 ring-foreground/10",
        surface: "overflow-hidden rounded-(--radius-surface) bg-background shadow-pane",
        pop: "rounded-(--radius-surface) bg-card shadow-pop",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
)
