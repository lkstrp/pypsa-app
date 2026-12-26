import { Columns2, Pin, PinOff, X, XSquare } from "lucide-react"
import { Button } from "@/components/ui/button"
import { MenuShortcut } from "@/lib/shortcuts/ShortcutKbd"
import { RenameInput } from "@/components/rename-input"
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu"
import { TabsTrigger } from "@/components/ui/tabs"
import { UnseenDot } from "@/components/unseen-dot"
import { cn } from "@/lib/utils"
import { unseenLabels, useUnseen } from "../attention"
import { tabKey } from "../codec"
import { useTabHighlighted } from "../highlight"
import { kindOf, type TabDescriptor } from "../kinds"
import { refKey, type Tab } from "../layout/model"
import { activeSlice, useLayoutStore } from "../layout/store"
import { finishRename, useRenameStore } from "../rename"
import type { TabKind } from "../types"
import { useEdgeDraggable } from "@/lib/use-edge-drag"
import type { DragSource } from "./resolve-drop"
import { isDragSource } from "./use-stage-drop"
import { nameFallback, type ResolvedSurface } from "./surface"

/** A resolved tab's icon, name and trailing status; the kind never changes, so the name hook is stable. */
function PillLabel({ desc, fallback }: { desc: TabDescriptor; fallback: string }) {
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
        <span className="truncate">{name ?? fallback}</span>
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
    <PillName desc={surface.desc} fallback={nameFallback(surface.renderer)} />
  ) : (
    <span className="truncate">{surface.token}</span>
  )
}

function PillName({ desc, fallback }: { desc: TabDescriptor; fallback: string }) {
  const kind = kindOf(desc) as TabKind<TabDescriptor>
  return <span className="truncate">{kind.useName(desc) ?? fallback}</span>
}

export function Pill({
  groupId,
  tab,
  surface,
  index,
  hidden,
  onlyTab,
  closeButton,
  canSplit,
  onClose,
  onCloseOthers,
}: {
  groupId: string
  tab: Tab
  surface: ResolvedSurface
  index: number
  /** Overflowed: kept mounted so it can be measured, but not shown. */
  hidden: boolean
  onlyTab: boolean
  /** The phone's way to close: the More menu and Delete stay the keyboard way. */
  closeButton: boolean
  canSplit: boolean
  onClose: () => void
  onCloseOthers: () => void
}) {
  const key = refKey(tab.ref)
  const atCap = useLayoutStore(
    (s) => (activeSlice(s)?.history.present.groups.length ?? 0) >= s.frame.maxGroups,
  )
  const marked = useTabHighlighted(surface.desc ? tabKey(surface.desc) : "")
  const { ref, dragging, closestEdge } = useEdgeDraggable<HTMLButtonElement>({
    dragData: { type: "pill", ref: tab.ref } satisfies DragSource,
    dropData: { type: "pill", groupId, index },
    allowedEdges: ["left", "right"],
    canDrop: isDragSource,
    isSelf: (source) => refKey((source as DragSource).ref) === key,
    enabled: !hidden,
  })
  return (
    <ContextMenu>
      <ContextMenuTrigger
        render={
          <TabsTrigger
            ref={ref}
            value={key}
            nativeButton={false}
            disabled={hidden}
            render={<div />}
            data-pill={key}
            data-highlighted={marked || undefined}
            aria-hidden={hidden || undefined}
            onKeyDown={(e) => {
              if (e.target === e.currentTarget && e.key === "Delete") onClose()
            }}
            onAuxClick={(e) => {
              if (e.button === 1) onClose()
            }}
            className={cn(
              "relative min-w-0 max-w-52 wide:max-w-96 cursor-pointer select-none gap-1.5 focus-visible:-outline-offset-2 group-data-[variant=pill]/tabs-list:flex-initial",
              hidden && "invisible absolute",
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
        {surface.desc ? (
          <PillLabel desc={surface.desc} fallback={nameFallback(surface.renderer)} />
        ) : (
          <span className="truncate">{surface.token}</span>
        )}
        {tab.pinned && <Pin aria-label="Pinned" className="size-3 shrink-0 fill-current" />}
        {tab.byAssistant && (
          <span
            role="img"
            aria-label="Placed by the assistant"
            className="size-1.5 shrink-0 rounded-full bg-primary"
          />
        )}
        {closeButton && (
          <Button
            variant="muted"
            size="icon-xs"
            aria-label="Close tab"
            tabIndex={-1}
            className="-mr-1.5"
            onClick={(e) => {
              e.stopPropagation()
              onClose()
            }}
          >
            <X />
          </Button>
        )}
      </ContextMenuTrigger>
      <ContextMenuContent>
        {tab.pinned ? (
          <ContextMenuItem onClick={() => useLayoutStore.getState().pin(tab.ref, false)}>
            <PinOff />
            Unpin
          </ContextMenuItem>
        ) : (
          <ContextMenuItem onClick={() => useLayoutStore.getState().pin(tab.ref, true)}>
            <Pin />
            Pin
          </ContextMenuItem>
        )}
        {canSplit && (
          <ContextMenuItem
            onClick={() => useLayoutStore.getState().newGroup(tab.ref, "right", groupId)}
            disabled={onlyTab || atCap}
          >
            <Columns2 />
            Move to new group
            <MenuShortcut id="group.new" />
          </ContextMenuItem>
        )}
        <ContextMenuSeparator />
        <ContextMenuItem onClick={onClose}>
          <X />
          Close
          <MenuShortcut id="tab.close" />
        </ContextMenuItem>
        <ContextMenuItem onClick={onCloseOthers} disabled={onlyTab}>
          <XSquare />
          Close others
        </ContextMenuItem>
      </ContextMenuContent>
    </ContextMenu>
  )
}
