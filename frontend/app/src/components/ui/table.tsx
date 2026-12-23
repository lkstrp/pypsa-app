"use client"

import * as React from "react"

import { cn } from "@/lib/utils"

/** A sticky first column paints over its neighbours, so it carries its own background and the row's hover tint. */
const PINNED_CELL = "sticky left-0 z-raised bg-card group-hover/row:bg-row-hover"

/** The pinned cell of a `canvas` row: on the page background, with the row's hover and current tints. */
const PINNED_CELL_CANVAS =
  "sticky left-0 z-raised bg-background group-hover/row:bg-row-hover-canvas group-aria-[current=true]/row:bg-accent!"

function TableComponent({ className, ...props }: React.ComponentProps<"table">) {
  return (
    <table
      data-slot="table"
      className={cn("w-full caption-bottom text-caption", className)}
      {...props}
    />
  )
}

function Table({ className, ...props }: React.ComponentProps<"table">) {
  return (
    <div
      data-slot="table-container"
      // A scroll container with no focusable child is unreachable by keyboard
      // (WCAG 2.1.1). tabIndex 0 lets arrow keys scroll it.
      tabIndex={0}
      className="relative w-full overflow-x-auto"
    >
      <TableComponent className={className} {...props} />
    </div>
  )
}

/** `sticky` holds the header at the top of its scroll box, on `--card` over a hairline shadow. */
function TableHeader({
  className,
  variant = "default",
  ...props
}: React.ComponentProps<"thead"> & { variant?: "default" | "sticky" }) {
  return (
    <thead
      data-slot="table-header"
      className={cn(
        "[&_tr]:border-b",
        variant === "sticky" && "sticky top-0 z-sticky bg-card shadow-header-rule",
        className,
      )}
      {...props}
    />
  )
}

function TableBody({ className, ...props }: React.ComponentProps<"tbody">) {
  return (
    <tbody
      data-slot="table-body"
      className={cn("[&_tr:last-child]:border-0", className)}
      {...props}
    />
  )
}

function TableFooter({ className, ...props }: React.ComponentProps<"tfoot">) {
  return (
    <tfoot
      data-slot="table-footer"
      className={cn("border-t bg-muted/50 font-medium [&>tr]:last:border-b-0", className)}
      {...props}
    />
  )
}

/**
 * `row` sits on the page card, `canvas` on the page background and is accented while `aria-current`,
 * `ground` is a faint ink tint for a table on the page ground.
 */
function TableRow({
  className,
  variant = "default",
  ...props
}: React.ComponentProps<"tr"> & { variant?: "default" | "row" | "canvas" | "ground" }) {
  return (
    <tr
      data-slot="table-row"
      className={cn(
        "border-b transition-colors data-[state=selected]:bg-muted",
        variant === "row" && "group/row hover:bg-row-hover has-aria-expanded:bg-row-hover",
        variant === "canvas" &&
          "group/row hover:bg-muted/50 has-aria-expanded:bg-muted/50 aria-[current=true]:bg-accent",
        variant === "ground" &&
          "group/row hover:bg-row-hover-ground has-aria-expanded:bg-row-hover-ground",
        variant === "default" && "hover:bg-muted/50 has-aria-expanded:bg-muted/50",
        className,
      )}
      {...props}
    />
  )
}

function TableHead({ className, ...props }: React.ComponentProps<"th">) {
  return (
    <th
      data-slot="table-head"
      className={cn(
        "px-2 py-1.25 text-left align-middle text-xs font-normal whitespace-nowrap text-muted-foreground [&:has([role=checkbox])]:pr-0",
        className,
      )}
      {...props}
    />
  )
}

function TableCell({ className, ...props }: React.ComponentProps<"td">) {
  return (
    <td
      data-slot="table-cell"
      className={cn(
        "px-2 py-1.25 align-middle whitespace-nowrap [&:has([role=checkbox])]:pr-0",
        className,
      )}
      {...props}
    />
  )
}

function TableCaption({ className, ...props }: React.ComponentProps<"caption">) {
  return (
    <caption
      data-slot="table-caption"
      className={cn("mt-4 text-sm text-muted-foreground", className)}
      {...props}
    />
  )
}

export {
  PINNED_CELL,
  PINNED_CELL_CANVAS,
  TableComponent,
  Table,
  TableHeader,
  TableBody,
  TableFooter,
  TableHead,
  TableRow,
  TableCell,
  TableCaption,
}
