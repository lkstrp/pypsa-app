import { Pin, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { RenameInput } from "@/components/rename-input"
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { UnseenDot } from "@/components/unseen-dot"
import { cn } from "@/lib/utils"
import { unseenLabels, useUnseen } from "../attention"
import { tabKey } from "../codec"
import { kindOf, type TabDescriptor } from "../kinds"
import { refKey, type Tab } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import { finishRename, useRenameStore } from "../rename"
import type { TabKind } from "../types"
import { useEdgeDraggable } from "@/lib/use-edge-drag"
import type { DragSource } from "./resolve-drop"
import { isDragSource } from "./use-stage-drop"
import type { ResolvedSurface } from "./surface"

/** A resolved tab's icon, name and trailing status; the kind never changes, so the name hook is stable. */
function PillLabel({ desc }: { desc: TabDescriptor }) {
  const kind = kindOf(desc) as TabKind<TabDescriptor>
  const name = kind.useName(desc)
  const rename = kind.useRename?.(desc) ?? null
  const editing = useRenameStore(
    (s) =>
      s.renaming?.where === "tab" &&
      s.renaming.kind === desc.kind &&
      s.renaming.key === kind.key(desc),
  )
  const unseen = useUnseen(tabKey(desc))
  return (
    <>
      <kind.Icon className="size-3.5 shrink-0 opacity-60" />
      {editing && rename ? (
        <RenameInput
          initial={name ?? ""}
          label="Rename tab"
          className="h-5"
          onDone={(value) => finishRename(value, name, rename)}
        />
      ) : (
        <span className="truncate">{name ?? "…"}</span>
      )}
      {kind.Glyph && <kind.Glyph desc={desc} />}
      {unseenLabels(desc, unseen).map((label) => (
        <UnseenDot key={label} label={label} />
      ))}
    </>
  )
}

/** The pill's name for a surface, also what the overflow menu lists. */
export function SurfaceName({ surface }: { surface: ResolvedSurface }) {
  return surface.desc ? (
    <PillName desc={surface.desc} />
  ) : (
    <span className="truncate">{surface.token}</span>
  )
}

function PillName({ desc }: { desc: TabDescriptor }) {
  const kind = kindOf(desc) as TabKind<TabDescriptor>
  return <span className="truncate">{kind.useName(desc) ?? "…"}</span>
}

export function Pill({
  paneId,
  tab,
  surface,
  index,
  active,
  hidden,
  onlyTab,
  onClose,
  onCloseOthers,
}: {
  paneId: string
  tab: Tab
  surface: ResolvedSurface
  index: number
  active: boolean
  /** Overflowed: kept mounted so it can be measured, but not shown. */
  hidden: boolean
  onlyTab: boolean
  onClose: () => void
  onCloseOthers: () => void
}) {
  const key = refKey(tab.ref)
  const { ref, dragging, closestEdge } = useEdgeDraggable<HTMLDivElement>({
    dragData: { type: "pill", ref: tab.ref } satisfies DragSource,
    dropData: { type: "pill", paneId, index },
    allowedEdges: ["left", "right"],
    canDrop: isDragSource,
    isSelf: (source) => refKey((source as DragSource).ref) === key,
    enabled: !hidden,
  })
  const activate = () => useLayoutStore.getState().activate(tab.ref)

  return (
    <ContextMenu>
      <ContextMenuTrigger
        render={
          <div
            ref={ref}
            data-pill={key}
            role="tab"
            aria-selected={active}
            aria-hidden={hidden || undefined}
            tabIndex={hidden ? -1 : 0}
            onClick={activate}
            onKeyDown={(e) => {
              // Keys from the Close button bubble up here; leave them to the button.
              if (e.target !== e.currentTarget) return
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault()
                activate()
              } else if (e.key === "Delete") {
                onClose()
              }
            }}
            onAuxClick={(e) => {
              if (e.button === 1) onClose()
            }}
            className={cn(
              "group relative flex h-7 min-w-0 max-w-52 cursor-pointer select-none items-center gap-1.5 rounded-full px-3 text-panel focus-visible:-outline-offset-2",
              hidden && "invisible absolute",
              active
                ? "bg-tab-active text-foreground"
                : "text-muted-foreground hover:bg-chrome hover:text-foreground",
              dragging && "opacity-40",
            )}
          />
        }
      >
        {closestEdge && (
          <span
            className={cn(
              "pointer-events-none absolute inset-y-0 z-overlay w-0.5 bg-primary",
              closestEdge === "left" ? "-left-px" : "-right-px",
            )}
          />
        )}
        {tab.pinned && <Pin aria-label="Pinned" className="size-3 shrink-0 fill-current" />}
        {tab.byAssistant && (
          <span
            role="img"
            aria-label="Placed by the assistant"
            className="size-1.5 shrink-0 rounded-full bg-primary"
          />
        )}
        {surface.desc ? (
          <PillLabel desc={surface.desc} />
        ) : (
          <span className="truncate">{surface.token}</span>
        )}
        <span className={cn("flex shrink-0", !active && "opacity-0 group-hover:opacity-100")}>
          <IconButton
            label="Close tab"
            size="icon-xs"
            tabIndex={hidden ? -1 : undefined}
            onClick={(e) => {
              e.stopPropagation()
              onClose()
            }}
          >
            <X className="size-3.5" />
          </IconButton>
        </span>
      </ContextMenuTrigger>
      <ContextMenuContent>
        {tab.pinned ? (
          <ContextMenuItem onClick={() => useLayoutStore.getState().pin(tab.ref, false)}>
            Unpin
          </ContextMenuItem>
        ) : (
          <ContextMenuItem onClick={() => useLayoutStore.getState().pin(tab.ref, true)}>
            Pin
          </ContextMenuItem>
        )}
        <ContextMenuSeparator />
        <ContextMenuItem onClick={onClose}>Close</ContextMenuItem>
        <ContextMenuItem onClick={onCloseOthers} disabled={onlyTab}>
          Close others
        </ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  )
}
