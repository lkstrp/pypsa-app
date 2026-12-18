import { cva } from "class-variance-authority"

export const tabsListVariants = cva(
  "group/tabs-list inline-flex w-fit items-center justify-center rounded-lg p-[3px] text-muted-foreground group-data-horizontal/tabs:h-8 group-data-vertical/tabs:h-fit group-data-vertical/tabs:flex-col data-[variant=line]:rounded-none",
  {
    variants: {
      variant: {
        default: "bg-muted",
        line: "gap-1 bg-transparent",
        pill: "gap-1 rounded-none bg-transparent p-0 group-data-horizontal/tabs:h-auto",
        nav: "w-full gap-0.5 bg-ground p-1 group-data-vertical/tabs:items-stretch",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
)
