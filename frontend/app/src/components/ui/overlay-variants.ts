import { cva } from "class-variance-authority"

/** The one surface of every menu, panel and popover. */
export const overlaySurface = "bg-card text-card-foreground shadow-pop rounded-(--radius-surface)"

/**
 * The row of an overlay, `menu` for verbs or `panel` for places, highlighted by `data-highlighted` only.
 */
export const overlayRowVariants = cva(
  "group/overlay-row relative flex w-full cursor-default items-center rounded-md text-sm outline-hidden select-none data-highlighted:bg-accent data-highlighted:text-accent-foreground focus:bg-accent focus:text-accent-foreground data-popup-open:bg-accent data-open:bg-accent data-disabled:pointer-events-none data-disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4 [:where(&>svg:first-child)]:text-muted-foreground data-highlighted:[&>svg:first-child]:text-foreground focus:[&>svg:first-child]:text-foreground",
  {
    variants: {
      tier: {
        menu: "h-7 gap-2 px-2 whitespace-nowrap",
        panel: "h-8 gap-2.5 px-2.5",
      },
      tone: {
        default: "",
        destructive:
          "text-destructive data-highlighted:bg-destructive/10 data-highlighted:text-destructive focus:bg-destructive/10 focus:text-destructive dark:data-highlighted:bg-destructive/20 dark:focus:bg-destructive/20 [&>svg:first-child]:text-destructive data-highlighted:[&>svg:first-child]:text-destructive focus:[&>svg:first-child]:text-destructive",
      },
    },
    defaultVariants: { tier: "menu", tone: "default" },
  },
)

/** A shortcut at the trailing edge of an overlay row. */
export const overlayShortcut = "ml-auto pl-4 text-xs text-muted-foreground tabular-nums"
