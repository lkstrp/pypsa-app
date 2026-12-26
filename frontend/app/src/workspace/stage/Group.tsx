import { useEffect, useRef, useState } from "react"
import {
  Ellipsis,
  House,
  PanelRight,
  Pin,
  PinOff,
  Plus,
  SlidersHorizontal,
  X,
  XSquare,
} from "lucide-react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { autoScrollForElements } from "@atlaskit/pragmatic-drag-and-drop-auto-scroll/element"
import { combine } from "@atlaskit/pragmatic-drag-and-drop/combine"
import { Button } from "@/components/ui/button"
import { ShellCard, ShellCardHeader } from "@/components/ui/shell-card"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { cn } from "@/lib/utils"
import { IconButton } from "@/components/icon-button"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { MenuShortcut } from "@/lib/shortcuts/ShortcutKbd"
import { useShortcutLabel } from "@/lib/shortcuts/store"
import { useShellStore } from "@/shell/store"
import { EMPTY_LAYOUT, refKey, type Group as GroupModel } from "../layout/model"
import { showInspector, toggleInspector } from "../actions"
import { useInspectorShowing } from "../window-fit"
import { activeSlice, focusedGroup, useLayoutStore } from "../layout/store"
import { closeOtherSurfaces, closeSurface } from "./close"
import { fitCount, slotCount, visibleIndexes } from "./fit"
import { GroupBody } from "./GroupBody"
import { Pill } from "./Pill"
import { UndoRedo } from "./UndoRedo"
import { MORE_VALUE, TabListPill } from "./TabList"
import { isDragSource } from "./use-stage-drop"
import { resolveDrop, type DropTarget } from "./resolve-drop"
import { usePickingLit } from "./picking"
import { resolveSurface } from "./surface"
import { useStripMetrics } from "./use-strip-metrics"

/**
 * One group: the pill strip, its buttons and the active surface. A press inside makes it the default target group.
 */
export function Group({
  group,
  index,
  last,
  projectId,
}: {
  group: GroupModel
  /** 1-based, left to right. */
  index: number
  /** The rightmost group, which carries undo and redo on desktop. */
  last: boolean
  projectId: string
}) {
  const inspectorKey = useShortcutLabel("inspector.toggle")
  const stripRef = useRef<HTMLDivElement>(null)
  const areaRef = useRef<HTMLDivElement>(null)
  const lit = usePickingLit(group.id)
  const surfaces = group.tabs.map((t) => resolveSurface(t.ref, projectId))
  const mobile = useIsMobile()
  // On a phone the active pill is wider by its close button, so a switch changes pill widths.
  const signature =
    group.tabs.map((t) => refKey(t.ref)).join("|") + (mobile ? `@${group.active}` : "")
  const metrics = useStripMetrics(stripRef, signature, areaRef)

  const fit = metrics
    ? fitCount(metrics.width, metrics.pillWidths, metrics.chipWidth, metrics.gap)
    : group.tabs.length
  const slots = Math.min(fit, slotCount(group.tabs.length))
  const shown = visibleIndexes(group.tabs.length, slots, group.active)
  const hiddenIndexes = group.tabs.map((_, i) => i).filter((i) => !shown.has(i))

  // The strip catches drops past the last pill.
  useEffect(() => {
    const list = areaRef.current
    if (!list) return
    const data: DropTarget = { type: "tail", groupId: group.id }
    return combine(
      dropTargetForElements({
        element: list,
        canDrop: ({ source }) => isDragSource(source.data),
        getData: () => data,
      }),
      autoScrollForElements({ element: list }),
    )
  }, [group.id])

  const activeSurface = surfaces[group.active] ?? null
  const activeTab = group.tabs[group.active]
  // Tokens of surfaces that showed the missing state (404 or another project's): they get no inspector.
  const [gone, setGone] = useState<ReadonlySet<string>>(() => new Set())
  const activeGone = !!activeSurface && gone.has(activeSurface.token)
  const hasInspector =
    !!activeSurface?.desc && !activeGone && !!activeSurface.renderer?.inspector.length
  // The phone's sheet, keyed by the tab and apart from the remembered `inspector` flag.
  const [sheetToken, setSheetToken] = useState<string | null>(null)
  const sheetOpen = !!activeSurface && sheetToken === activeSurface.token
  const inspectorShowing = !!useInspectorShowing(group.id, activeTab?.ref)
  // Whether this group had focus before the latest pointerdown focused it: in an unfocused group the
  // Inspector button means "show", not "toggle the remembered flag".
  const focusedBeforePointer = useRef(false)
  const closeAt = (i: number) => closeSurface(surfaces[i])
  const closeOthersAt = (i: number) =>
    closeOtherSurfaces(
      group.tabs[i].ref,
      surfaces.filter((_, j) => j !== i && !group.tabs[j].pinned),
    )

  return (
    <ShellCard
      role="region"
      aria-label={`Tab group ${index}`}
      data-group-id={group.id}
      data-target={lit ? "" : undefined}
      className={cn("h-full", lit && "ring-2 ring-inset ring-ring")}
      onPointerDownCapture={() => {
        const s = useLayoutStore.getState()
        focusedBeforePointer.current = focusedGroup(s)?.id === group.id
        s.focusGroup(group.id)
      }}
      header={
        <ShellCardHeader
          data-tabstrip={group.id}
          actions={
            <>
              {last && !mobile && <UndoRedo />}
              <DropdownMenu>
                <Tooltip>
                  <TooltipTrigger
                    render={
                      <DropdownMenuTrigger
                        render={<Button aria-label="More" variant="muted" size="icon-xs" />}
                      />
                    }
                  >
                    <Ellipsis className="size-3.5" />
                  </TooltipTrigger>
                  <TooltipContent>More</TooltipContent>
                </Tooltip>
                <DropdownMenuContent align="end">
                  {activeTab && (
                    <DropdownMenuItem
                      onClick={() =>
                        useLayoutStore.getState().pin(activeTab.ref, !activeTab.pinned)
                      }
                    >
                      {activeTab.pinned ? <PinOff /> : <Pin />}
                      {activeTab.pinned ? "Unpin" : "Pin"}
                    </DropdownMenuItem>
                  )}
                  {activeTab && <DropdownMenuSeparator />}
                  <DropdownMenuItem disabled={!activeTab} onClick={() => closeAt(group.active)}>
                    <X />
                    Close
                    <MenuShortcut id="tab.close" />
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    disabled={group.tabs.length <= 1}
                    onClick={() => closeOthersAt(group.active)}
                  >
                    <XSquare />
                    Close others
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
              {hasInspector && mobile && (
                <IconButton
                  label="Inspector"
                  variant="muted"
                  size="icon-xs"
                  aria-haspopup="dialog"
                  aria-expanded={sheetOpen}
                  onClick={() => setSheetToken(activeSurface.token)}
                >
                  <SlidersHorizontal className="size-3.5" />
                </IconButton>
              )}
              {hasInspector && !mobile && (
                <IconButton
                  label="Inspector"
                  shortcut={inspectorKey}
                  variant={inspectorShowing ? "ghost" : "muted"}
                  size="icon-xs"
                  aria-pressed={inspectorShowing}
                  onClick={(e) => {
                    const s = useLayoutStore.getState()
                    // A keyboard click (detail 0) has no pointerdown, so focus is still as it was.
                    const wasFocused =
                      e.detail > 0 ? focusedBeforePointer.current : focusedGroup(s)?.id === group.id
                    s.focusGroup(group.id)
                    if (wasFocused) toggleInspector()
                    else showInspector()
                  }}
                >
                  <PanelRight className="size-3.5" />
                </IconButton>
              )}
            </>
          }
        >
          <div ref={areaRef} className="flex min-w-0 flex-1 items-center gap-1">
            <Tabs
              value={activeTab ? refKey(activeTab.ref) : ""}
              onValueChange={(value) => {
                const tab = group.tabs.find((t) => refKey(t.ref) === value)
                if (tab && value !== MORE_VALUE) useLayoutStore.getState().activate(tab.ref)
              }}
              className="min-w-0 gap-0"
            >
              <TabsList
                ref={stripRef}
                variant="pill"
                className="relative w-full min-w-0 justify-start overflow-clip"
              >
                {group.tabs.map((tab, i) => (
                  <Pill
                    key={refKey(tab.ref)}
                    groupId={group.id}
                    tab={tab}
                    surface={surfaces[i]}
                    index={i}
                    hidden={!shown.has(i)}
                    onlyTab={group.tabs.length === 1}
                    closeButton={mobile && i === group.active}
                    canSplit={!mobile}
                    onClose={() => closeAt(i)}
                    onCloseOthers={() => closeOthersAt(i)}
                  />
                ))}
                {hiddenIndexes.length > 0 && (
                  <TabListPill
                    groupId={group.id}
                    tabs={group.tabs}
                    surfaces={surfaces}
                    hidden={hiddenIndexes}
                    onClose={closeAt}
                  />
                )}
              </TabsList>
            </Tabs>
            <IconButton
              label="Add a tab to this group"
              variant="muted"
              size="icon-xs"
              data-strip-aside=""
              onClick={() => useShellStore.getState().openPaletteFor(group.id)}
            >
              <Plus className="size-3.5" />
            </IconButton>
          </div>
        </ShellCardHeader>
      }
    >
      {activeSurface && (
        <GroupBody
          groupId={group.id}
          surface={activeSurface}
          onClose={() => closeSurface(activeSurface)}
          gone={activeGone}
          sheet={{ open: sheetOpen, onClose: () => setSheetToken(null) }}
          onGone={() =>
            setGone((s) => (s.has(activeSurface.token) ? s : new Set(s).add(activeSurface.token)))
          }
          allow={(source, target) => {
            const layout = activeSlice(useLayoutStore.getState())?.history.present ?? EMPTY_LAYOUT
            const { maxGroups } = useLayoutStore.getState().frame
            return resolveDrop(layout, source, target, maxGroups) !== null
          }}
        />
      )}
    </ShellCard>
  )
}

/** The header of the empty stage's card: the active Home pill and the +, which opens the palette for the stage. */
export function EmptyStageHeader() {
  return (
    <ShellCardHeader>
      <Tabs value="home" className="min-w-0 gap-0">
        <TabsList variant="pill">
          <TabsTrigger value="home" className="gap-1.5">
            <House className="size-3.5 shrink-0 opacity-60" />
            Home
          </TabsTrigger>
        </TabsList>
      </Tabs>
      <IconButton
        label="Add a tab to this group"
        variant="muted"
        size="icon-xs"
        onClick={() => useShellStore.getState().setPaletteOpen(true)}
      >
        <Plus className="size-3.5" />
      </IconButton>
    </ShellCardHeader>
  )
}
