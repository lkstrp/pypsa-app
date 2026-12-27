import type { ReactNode } from "react"
import { ChevronDown, ChevronRight } from "lucide-react"
import { Item } from "@/components/ui/item"
import { RunStatusGlyph } from "@/components/run-status"
import { Row } from "@/components/list-rows"
import { RenameInput } from "@/components/rename-input"
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { DropdownMenuItem, DropdownMenuSeparator } from "@/components/ui/dropdown-menu"
import { UnseenDot } from "@/components/unseen-dot"
import { finishRename, useEntryDrag, type RowMenuItem } from "@/workspace"
import type { LibraryGroup, LibraryRow as RowModel } from "./model"

const STATUS = {
  running: { glyph: "RUNNING", label: "Running" },
  queued: { glyph: "QUEUED", label: "Queued" },
  failed: { glyph: "FAILED", label: "Failed" },
} as const

/** Row actions with the destructive ones last, set apart by a separator. */
function orderMenu(menu: readonly RowMenuItem[]) {
  const safe = menu.filter((i) => !i.destructive)
  const destructive = menu.filter((i) => i.destructive)
  return { safe, destructive }
}

/** A row's or group's actions as menu items, where `kind` picks the dropdown or context-menu parts. */
function RowMenuItems({
  menu,
  kind,
}: {
  menu: readonly RowMenuItem[]
  kind: "dropdown" | "context"
}) {
  const { safe, destructive } = orderMenu(menu)
  const Item = kind === "dropdown" ? DropdownMenuItem : ContextMenuItem
  const Separator = kind === "dropdown" ? DropdownMenuSeparator : ContextMenuSeparator
  const render = (item: RowMenuItem) => (
    <Item
      key={item.label}
      variant={item.destructive ? "destructive" : "default"}
      onClick={item.onSelect}
    >
      <item.icon />
      {item.label}
    </Item>
  )
  return (
    <>
      {safe.map(render)}
      {safe.length > 0 && destructive.length > 0 && <Separator />}
      {destructive.map(render)}
    </>
  )
}

/** The dot on a row that wants the user's eye. */
function AttentionDot() {
  return (
    <span
      role="img"
      aria-label="Needs attention"
      className="size-1.5 shrink-0 rounded-full bg-primary"
    />
  )
}

/** A foldable group's toggle header, with the group's menu on right-click. */
export function GroupHeader({
  group,
  folded,
  onToggle,
}: {
  group: LibraryGroup
  folded: boolean
  onToggle: () => void
}) {
  const button = (
    <Item
      variant="row"
      size="xs"
      render={
        <button type="button" aria-expanded={!folded} title={group.title} onClick={onToggle} />
      }
      className="h-6 min-w-0 flex-nowrap gap-1 border-0 pt-1 pr-2 pb-0 pl-6 text-left text-xs font-medium text-muted-foreground hover:text-foreground max-md:min-h-11 max-md:pt-0"
    >
      {group.icon}
      <span className="truncate">{group.label}</span>
      {group.attention && <AttentionDot />}
      {folded ? (
        <ChevronRight className="ml-auto size-3 shrink-0" />
      ) : (
        <ChevronDown className="ml-auto size-3 shrink-0" />
      )}
    </Item>
  )
  if (group.menu.length === 0) return button
  return (
    <ContextMenu>
      <ContextMenuTrigger render={<div />}>{button}</ContextMenuTrigger>
      <ContextMenuContent>
        <RowMenuItems menu={group.menu} kind="context" />
      </ContextMenuContent>
    </ContextMenu>
  )
}

/** One library entry with its row menu, draggable onto the stage. */
export function LibraryRow({
  row,
  onOpen,
  rename,
  active,
  open,
}: {
  /** Whether a group shows the row's surface. */
  active: boolean
  /** Whether it has a tab on the stage. */
  open: boolean
  row: RowModel
  onOpen: () => void
  /** The commit of the inline rename running on this row, if any. */
  rename: ((name: string) => void) | null
}) {
  const openable = !row.note
  // A row that cannot open is no drag source either.
  const ref = useEntryDrag<HTMLDivElement>(row.desc, openable)

  const status = row.status && STATUS[row.status]
  const trailing: ReactNode = (
    <>
      {row.trailing}
      {status && (
        <span role="status" aria-label={status.label} className="flex">
          <RunStatusGlyph status={status.glyph} className="size-3.5" />
        </span>
      )}
      {row.attention && <AttentionDot />}
      {row.unseen.map((label) => (
        <UnseenDot key={label} label={label} />
      ))}
    </>
  )
  const label = rename ? (
    <RenameInput
      initial={row.label}
      label={`Rename ${row.label}`}
      className="max-md:min-h-11"
      onDone={(value) => finishRename(value, row.label, rename)}
    />
  ) : (
    row.label
  )

  const body = (
    <Row
      disabled={!openable}
      onClick={rename || !openable ? undefined : onOpen}
      icon={row.icon}
      label={label}
      subtitle={row.note ?? row.detail}
      title={row.title ?? row.label}
      trailing={trailing}
      variant="view"
      active={active}
      open={open && !active}
      className="group/row pl-6"
      menu={
        row.menu.length
          ? {
              label: "Row actions",
              reveal: true,
              content: <RowMenuItems menu={row.menu} kind="dropdown" />,
            }
          : undefined
      }
    />
  )
  return (
    <div ref={ref}>
      {row.menu.length ? (
        <ContextMenu>
          <ContextMenuTrigger render={<div />}>{body}</ContextMenuTrigger>
          <ContextMenuContent>
            <RowMenuItems menu={row.menu} kind="context" />
          </ContextMenuContent>
        </ContextMenu>
      ) : (
        body
      )}
    </div>
  )
}
