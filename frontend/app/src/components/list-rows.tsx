import { MoreHorizontal } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Item, ItemActions, ItemContent, ItemMedia } from "@/components/ui/item"
import { cn } from "@/lib/utils"

/** Narrow-list building blocks shared by the workspace's side panels. */

export function Row({
  active,
  onClick,
  onDoubleClick,
  leading,
  icon,
  label,
  subtitle,
  trailing,
  menu,
  title,
  role = "button",
  ariaSelected,
  disabled,
  className,
  variant = "panel",
  open,
  link,
  onPointerEnter,
  onPointerLeave,
  onPointerDown,
  onPointerUp,
  onPointerCancel,
  onFocus,
  onBlur,
}: {
  active?: boolean
  onClick?: () => void
  onDoubleClick?: () => void
  /** Rendered before the icon, e.g. a folder's chevron or a spacer of its width. */
  leading?: React.ReactNode
  icon?: React.ReactNode
  label: React.ReactNode
  /** Second, muted line. Without one the row keeps its single-line height. */
  subtitle?: React.ReactNode
  trailing?: React.ReactNode
  /**
   * The row's actions menu, behind an `icon-xs` trigger after `trailing`. With
   * `reveal` the trigger shows only on hover or keyboard focus, and while its menu is open;
   * on a `view` row it then takes the place of `trailing`.
   */
  menu?: { label: string; content: React.ReactNode; reveal?: boolean }
  title?: string
  /** Overrides the default "button" role, e.g. "option" inside a listbox. */
  role?: string
  ariaSelected?: boolean
  /** Greys the row out and drops its click handlers, e.g. an unpickable file. */
  disabled?: boolean
  className?: string
  /** `view` is the 28px rounded row of a rail view. */
  variant?: "panel" | "view"
  /** What the row stands for is open in a tab. */
  open?: boolean
  /** Cross-link highlight: "fill" for a linked row, "fade" for an unlinked one in a linked section. */
  link?: "fill" | "fade"
  onPointerEnter?: () => void
  onPointerLeave?: () => void
  onPointerDown?: () => void
  onPointerUp?: () => void
  onPointerCancel?: () => void
  onFocus?: () => void
  onBlur?: (e: React.FocusEvent<HTMLElement>) => void
}) {
  const view = variant === "view"
  const swap = view && !!menu?.reveal
  return (
    // A div with role="button" by default, since the Item slots below are divs and
    // invalid inside a real <button>. onKeyDown restores native-button Enter/Space activation,
    // but only for keys pressed on the row itself: a control in a slot handles its own keys.
    <Item
      variant={view ? "view" : "row"}
      size="xs"
      role={role}
      // An "option" row's focus belongs to its listbox container, not the row itself.
      tabIndex={role === "option" || disabled ? -1 : 0}
      onClick={disabled ? undefined : onClick}
      onDoubleClick={disabled ? undefined : onDoubleClick}
      onKeyDown={(e) => {
        if (disabled || e.target !== e.currentTarget) return
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault()
          onClick?.()
        }
      }}
      title={title}
      data-link={link}
      data-current={active || undefined}
      onPointerEnter={onPointerEnter}
      onPointerLeave={onPointerLeave}
      onPointerDown={onPointerDown}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerCancel}
      onFocus={onFocus}
      onBlur={onBlur}
      // A colour change alone says nothing to a screen reader.
      aria-current={role === "button" && active ? "true" : undefined}
      aria-selected={ariaSelected}
      aria-description={open ? "Open in a tab" : undefined}
      aria-disabled={disabled || undefined}
      className={cn(
        "w-full flex-nowrap border-0 py-0 text-panel focus-visible:ring-2 focus-visible:ring-inset",
        !view && "gap-1.5 rounded-none px-5",
        subtitle ? "py-0.5" : view ? "h-7" : "h-6",
        (open || (view && active)) && "font-medium",
        link === "fade" && "opacity-45",
        disabled && "opacity-50",
        menu?.reveal && "group/row",
        className,
      )}
    >
      {leading && (
        <span data-slot="row-leading" className="flex shrink-0">
          {leading}
        </span>
      )}
      {icon && <ItemMedia className="shrink-0">{icon}</ItemMedia>}
      <ItemContent className="min-w-0 gap-0">
        <span className="truncate">{label}</span>
        {subtitle && <span className="truncate text-2xs text-muted-foreground">{subtitle}</span>}
      </ItemContent>
      {(trailing || menu) && (
        <ItemActions
          className={cn(
            "shrink-0",
            view && "font-normal",
            // No width of its own for the hidden menu: an empty value leaves the name the whole row.
            swap
              ? "relative -ml-2 justify-end pointer-coarse:ml-0 pointer-fine:group-hover/row:min-w-8 pointer-fine:group-focus-visible/row:min-w-8 pointer-fine:group-has-[button:focus-visible]/row:min-w-8 pointer-fine:group-has-[[data-popup-open]]/row:min-w-8"
              : "pl-2",
          )}
        >
          {swap ? (
            <span
              data-slot="row-value"
              className="flex items-center gap-2 pl-4 empty:hidden pointer-fine:group-hover/row:opacity-0 pointer-fine:group-focus-visible/row:opacity-0 pointer-fine:group-has-[button:focus-visible]/row:opacity-0 pointer-fine:group-has-[[data-popup-open]]/row:opacity-0"
            >
              {trailing}
            </span>
          ) : (
            trailing
          )}
          {menu && <RowMenu {...menu} overlay={swap} touch={view} />}
        </ItemActions>
      )}
    </Item>
  )
}

function RowMenu({
  label,
  content,
  reveal,
  overlay,
  touch,
}: NonNullable<Parameters<typeof Row>[0]["menu"]> & {
  overlay: boolean
  /** A rail view's row, whose trigger is a thumb target below `md`. */
  touch: boolean
}) {
  return (
    // React events bubble out of the menu's portal, and Enter or a click would activate the row.
    <span
      data-slot="row-menu"
      data-reveal={reveal || undefined}
      onClick={(e) => e.stopPropagation()}
      onKeyDown={(e) => e.stopPropagation()}
      className={cn(
        "flex",
        reveal &&
          "opacity-0 group-hover/row:opacity-100 has-[button:focus-visible]:opacity-100 has-[[data-popup-open]]:opacity-100",
        overlay &&
          "absolute top-1/2 right-0 -translate-y-1/2 group-focus-visible/row:opacity-100 pointer-coarse:static pointer-coarse:translate-y-0 pointer-coarse:opacity-100",
      )}
    >
      <DropdownMenu>
        <DropdownMenuTrigger
          render={
            <IconButton
              label={label}
              size="icon-xs"
              className={touch ? "max-md:size-11" : undefined}
            />
          }
        >
          <MoreHorizontal className="size-3.5" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">{content}</DropdownMenuContent>
      </DropdownMenu>
    </span>
  )
}

export function EmptyList({
  children,
  className,
}: {
  children: React.ReactNode
  className?: string
}) {
  return (
    <div className={cn("px-5 py-2 text-panel text-muted-foreground", className)}>{children}</div>
  )
}

/**
 * A failed query, so a dead backend never reads as "nothing here yet". Padded
 * for a panel, so a page caller passes `rounded-lg border p-6`.
 */
export function ErrorState({
  error,
  className,
  onRetry,
}: {
  error: unknown
  className?: string
  onRetry?: () => void
}) {
  return (
    <Alert
      variant="destructive"
      className={cn("gap-1.5 rounded-none border-0 px-5 py-2 text-panel", className)}
    >
      <AlertTitle>{error instanceof Error ? error.message : String(error)}</AlertTitle>
      {/* Reads do not refetch on focus, so without this a blip strands the view. */}
      {onRetry && (
        <AlertDescription className="mt-1.5">
          <Button variant="outline" size="sm" className="max-md:min-h-11" onClick={onRetry}>
            Retry
          </Button>
        </AlertDescription>
      )}
    </Alert>
  )
}
