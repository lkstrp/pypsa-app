"use client"

import * as React from "react"
import { Autocomplete } from "@base-ui/react/autocomplete"

import { cn } from "@/lib/utils"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { InputGroup, InputGroupAddon } from "@/components/ui/input-group"
import { SearchIcon } from "lucide-react"

/**
 * Command palette parts on Base UI Autocomplete, rendered inline inside a
 * dialog. Filtering is external. The consumer passes pre-filtered `items`
 * (see palette/search.ts) and controls the query via `value`/`onValueChange`.
 */
function Command({
  className,
  children,
  variant = "default",
  ...props
}: React.ComponentProps<typeof Autocomplete.Root> & {
  className?: string
  /** `palette` is the title-bar palette, on a Card `pop` surface with its own rows. */
  variant?: "default" | "palette"
}) {
  return (
    <Autocomplete.Root inline open mode="none" autoHighlight="always" keepHighlight {...props}>
      <div
        data-slot="command"
        data-variant={variant}
        className={cn(
          "flex size-full flex-col overflow-hidden rounded-xl! bg-popover p-1 text-popover-foreground data-[variant=palette]:rounded-(--radius-surface)! data-[variant=palette]:bg-transparent data-[variant=palette]:p-0",
          className,
        )}
      >
        {children}
      </div>
    </Autocomplete.Root>
  )
}

function CommandDialog({
  title = "Command Palette",
  description = "Search for a command to run...",
  children,
  className,
  showCloseButton = false,
  ...props
}: Omit<React.ComponentProps<typeof Dialog>, "children"> & {
  title?: string
  description?: string
  className?: string
  showCloseButton?: boolean
  children: React.ReactNode
}) {
  return (
    <Dialog {...props}>
      <DialogHeader className="sr-only">
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>{description}</DialogDescription>
      </DialogHeader>
      <DialogContent
        className={cn("top-1/3 translate-y-0 overflow-hidden rounded-xl! p-0", className)}
        showCloseButton={showCloseButton}
      >
        {children}
      </DialogContent>
    </Dialog>
  )
}

function CommandInput({
  className,
  hint,
  ...props
}: React.ComponentProps<typeof Autocomplete.Input> & {
  /** Shown at the right of the field, the `esc` key in the palette. */
  hint?: React.ReactNode
}) {
  return (
    <div
      data-slot="command-input-wrapper"
      className="p-1 pb-0 in-data-[variant=palette]:border-b in-data-[variant=palette]:p-0"
    >
      <InputGroup className="h-8! rounded-lg! border-input/30 bg-input/30 shadow-none! *:data-[slot=input-group-addon]:pl-2! in-data-[variant=palette]:h-[38px]! in-data-[variant=palette]:rounded-none! in-data-[variant=palette]:border-0! in-data-[variant=palette]:bg-transparent! in-data-[variant=palette]:px-1 in-data-[variant=palette]:has-[[data-slot=input-group-control]:focus-visible]:ring-0">
        <Autocomplete.Input
          data-slot="command-input"
          className={cn(
            "w-full text-sm outline-hidden disabled:cursor-not-allowed disabled:opacity-50",
            className,
          )}
          {...props}
        />
        <InputGroupAddon>
          <SearchIcon className="size-4 shrink-0 opacity-50" />
        </InputGroupAddon>
        {hint && <InputGroupAddon align="inline-end">{hint}</InputGroupAddon>}
      </InputGroup>
    </div>
  )
}

function CommandList({ className, ...props }: React.ComponentProps<typeof Autocomplete.List>) {
  return (
    <Autocomplete.List
      data-slot="command-list"
      className={cn(
        "no-scrollbar max-h-72 scroll-py-1 overflow-x-hidden overflow-y-auto outline-none in-data-[variant=palette]:max-h-[500px] in-data-[variant=palette]:pb-1.5 wide:in-data-[variant=palette]:max-h-[620px]",
        className,
      )}
      {...props}
    />
  )
}

function CommandEmpty({ className, ...props }: React.ComponentProps<typeof Autocomplete.Empty>) {
  return (
    <Autocomplete.Empty
      data-slot="command-empty"
      className={cn(
        "py-6 text-center text-sm empty:p-0 in-data-[variant=palette]:text-muted-foreground",
        className,
      )}
      {...props}
    />
  )
}

function CommandGroup({
  className,
  heading,
  children,
  ...props
}: React.ComponentProps<typeof Autocomplete.Group> & { heading?: React.ReactNode }) {
  return (
    <Autocomplete.Group
      data-slot="command-group"
      className={cn("overflow-hidden p-1 text-foreground", className)}
      {...props}
    >
      {heading && (
        <Autocomplete.GroupLabel
          data-slot="command-group-heading"
          className="px-2 py-1.5 text-xs font-medium text-muted-foreground"
        >
          {heading}
        </Autocomplete.GroupLabel>
      )}
      {children}
    </Autocomplete.Group>
  )
}

function CommandItem({ className, ...props }: React.ComponentProps<typeof Autocomplete.Item>) {
  return (
    <Autocomplete.Item
      data-slot="command-item"
      className={cn(
        "group/command-item relative flex cursor-default items-center gap-2 rounded-sm px-2 py-1.5 text-sm outline-hidden select-none in-data-[slot=dialog-content]:rounded-lg! data-[disabled]:pointer-events-none data-[disabled]:opacity-50 data-[highlighted]:bg-muted data-[highlighted]:text-foreground in-data-[variant=palette]:data-[highlighted]:bg-accent [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4 data-[highlighted]:*:[svg]:text-foreground",
        className,
      )}
      {...props}
    />
  )
}

/** The palette's key hints under the list. */
function CommandFooter({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="command-footer"
      className={cn(
        "flex items-center gap-3 border-t px-3 py-[7px] text-xs text-muted-foreground",
        className,
      )}
      {...props}
    />
  )
}

export {
  CommandFooter,
  Command,
  CommandDialog,
  CommandInput,
  CommandList,
  CommandEmpty,
  CommandGroup,
  CommandItem,
}
