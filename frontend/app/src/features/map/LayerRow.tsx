/** One row of the Layers pane. */
import { useRef, useState } from "react"
import {
  AlertTriangle,
  CircleAlert,
  Copy,
  Eye,
  EyeOff,
  Grid3x3,
  GripVertical,
  Network,
  Pencil,
  Shapes,
  Trash2,
  Wrench,
  Check,
  PieChart,
  type LucideIcon,
} from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Row } from "@/components/list-rows"
import { DropdownMenuItem, DropdownMenuSeparator } from "@/components/ui/dropdown-menu"
import { RenameInput } from "@/components/rename-input"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { cn } from "@/lib/utils"
import { useEdgeDraggable } from "@/lib/use-edge-drag"
import type { LayerRowModel } from "./model"

/** The drag payload type shared by the rows and the pane's drop monitor. */
export const LAYER_DRAG = "layer"

const TYPE_ICONS: Record<string, LucideIcon> = {
  grid: Grid3x3,
  geometry: Shapes,
  capacity_map: PieChart,
  network: Network,
}

/** What an editor can do with a row; absent for a viewer. */
export interface LayerRowEdit {
  onToggle(): void
  onRename(name: string): void
  onDuplicate(): void
  /** Present while the source changed. */
  onMarkSeen?(): void
  /** Present while the source is missing. */
  onRepair?(): void
  onRemove(): void
  onMove(delta: -1 | 1): void
}

export function LayerRow({
  row,
  selected,
  onSelect,
  edit,
}: {
  row: LayerRowModel
  selected: boolean
  onSelect(): void
  edit?: LayerRowEdit
}) {
  const [renaming, setRenaming] = useState(false)
  const grip = useRef<HTMLButtonElement>(null)
  const data = { type: LAYER_DRAG, id: row.id }
  const { ref, dragging, closestEdge } = useEdgeDraggable<HTMLLIElement>({
    dragData: data,
    dropData: data,
    allowedEdges: ["top", "bottom"],
    canDrop: (source) => source.type === LAYER_DRAG,
    isSelf: (source) => source.id === row.id,
    handle: grip,
    enabled: !!edit,
  })
  const Icon = Object.hasOwn(TYPE_ICONS, row.type) ? TYPE_ICONS[row.type]! : Shapes
  // Missing and changed rows use their mark, any other state is written out.
  const showState = !!row.stateText && row.status === "ok"
  const muted = row.hidden || row.status === "missing" || !!row.note

  const status =
    row.status === "missing" ? (
      <StatusMark label="Source missing">
        <AlertTriangle className="size-3.5 text-warning" />
      </StatusMark>
    ) : row.status === "changed" ? (
      <StatusMark label="Source changed">
        <span className="size-1.5 rounded-full bg-primary" />
      </StatusMark>
    ) : row.note || row.stateText ? (
      // A failed or not yet drawable layer says why, as a time note does.
      <StatusMark label={(row.note ?? row.stateText) as string}>
        <CircleAlert className="size-3.5" />
      </StatusMark>
    ) : null

  const menu = edit && [
    <DropdownMenuItem key="rename" onClick={() => setRenaming(true)}>
      <Pencil className="size-4" />
      Rename
    </DropdownMenuItem>,
    <DropdownMenuItem key="duplicate" onClick={edit.onDuplicate}>
      <Copy className="size-4" />
      Duplicate
    </DropdownMenuItem>,
    edit.onMarkSeen && (
      <DropdownMenuItem key="seen" onClick={edit.onMarkSeen}>
        <Check className="size-4" />
        Mark as seen
      </DropdownMenuItem>
    ),
    edit.onRepair && (
      <DropdownMenuItem key="repair" onClick={edit.onRepair}>
        <Wrench className="size-4" />
        Repair…
      </DropdownMenuItem>
    ),
    <DropdownMenuSeparator key="remove-separator" />,
    <DropdownMenuItem key="remove" variant="destructive" onClick={edit.onRemove}>
      <Trash2 className="size-4" />
      Remove
    </DropdownMenuItem>,
  ]

  return (
    <li ref={ref} className={cn("group/row relative", dragging && "opacity-40")}>
      {closestEdge && (
        <div
          aria-hidden
          className={cn(
            "pointer-events-none absolute inset-x-0 z-raised h-0.5 bg-primary",
            closestEdge === "top" ? "-top-px" : "-bottom-px",
          )}
        />
      )}
      <Row
        active={selected}
        onClick={onSelect}
        className={cn(
          "pl-1",
          muted && "text-muted-foreground",
          // With a second line the icons sit on the title line (20px), not the block's middle.
          showState &&
            "items-start [&>[data-slot=item-actions]]:h-5 [&>[data-slot=item-media]]:h-5 [&>[data-slot=row-leading]]:h-5 [&>[data-slot=row-leading]]:items-center",
        )}
        leading={
          edit ? (
            <button
              ref={grip}
              type="button"
              aria-label={`Reorder ${row.name}`}
              className="cursor-grab rounded-sm p-0.5 text-muted-foreground opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100 active:cursor-grabbing max-md:opacity-100"
              onClick={(e) => e.stopPropagation()}
              onKeyDown={(e) => {
                if (e.key === "ArrowUp" || e.key === "ArrowDown") {
                  e.preventDefault()
                  edit.onMove(e.key === "ArrowUp" ? -1 : 1)
                }
                e.stopPropagation()
              }}
            >
              <GripVertical className="size-3.5" />
            </button>
          ) : undefined
        }
        icon={<Icon className="size-4" />}
        subtitle={
          showState ? (
            <span
              title={row.stateText ?? undefined}
              className={cn("block truncate", row.stateError && "text-destructive")}
            >
              {row.stateText}
            </span>
          ) : undefined
        }
        label={
          renaming && edit ? (
            <RenameInput
              initial={row.name}
              label={`Rename ${row.name}`}
              onDone={(value) => {
                setRenaming(false)
                const name = value?.trim()
                if (name && name !== row.name) edit.onRename(name)
              }}
            />
          ) : (
            row.name
          )
        }
        trailing={
          <>
            {status}
            {edit && (
              <IconButton
                label={`${row.hidden ? "Show" : "Hide"} ${row.name}`}
                size="icon-xs"
                onClick={(e) => {
                  e.stopPropagation()
                  edit.onToggle()
                }}
                onKeyDown={(e) => e.stopPropagation()}
              >
                {row.hidden ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
              </IconButton>
            )}
          </>
        }
        menu={menu ? { label: `Actions for ${row.name}`, reveal: true, content: menu } : undefined}
      />
    </li>
  )
}

function StatusMark({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <span role="img" aria-label={label} className="flex w-5 items-center justify-center" />
        }
      >
        {children}
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  )
}
