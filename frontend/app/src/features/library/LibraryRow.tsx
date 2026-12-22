import type { ReactNode } from "react"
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
import type { LibraryRow as RowModel } from "./model"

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
export function RowMenuItems({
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
export function AttentionDot() {
  return (
    <span
      role="img"
      aria-label="Needs attention"
      className="size-1.5 shrink-0 rounded-full bg-primary"
    />
  )
}

/** One library entry: icon, label, note, status glyph and attention dot, a row menu, draggable onto the stage. */
export function LibraryRow({
  row,
  onOpen,
  rename,
}: {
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
      subtitle={row.note}
      title={row.title ?? row.label}
      trailing={trailing}
      className="group/row"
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
