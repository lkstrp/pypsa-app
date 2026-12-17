import type { ReactNode } from "react"
import { RunStatusGlyph } from "@/components/run-status"
import { Row } from "@/components/list-rows"
import { RenameInput } from "@/components/rename-input"
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { DropdownMenuItem } from "@/components/ui/dropdown-menu"
import { UnseenDot } from "@/components/unseen-dot"
import { finishRename, useEntryDrag } from "@/workspace"
import type { LibraryRow as RowModel } from "./model"

const STATUS = {
  running: { glyph: "RUNNING", label: "Running" },
  queued: { glyph: "QUEUED", label: "Queued" },
  failed: { glyph: "FAILED", label: "Failed" },
} as const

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
              content: row.menu.map((item) => (
                <DropdownMenuItem
                  key={item.label}
                  variant={item.destructive ? "destructive" : "default"}
                  onClick={item.onSelect}
                >
                  <item.icon className="size-4" />
                  {item.label}
                </DropdownMenuItem>
              )),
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
            {row.menu.map((item) => (
              <ContextMenuItem
                key={item.label}
                variant={item.destructive ? "destructive" : "default"}
                onClick={item.onSelect}
              >
                <item.icon className="size-4" />
                {item.label}
              </ContextMenuItem>
            ))}
          </ContextMenuContent>
        </ContextMenu>
      ) : (
        body
      )}
    </div>
  )
}
