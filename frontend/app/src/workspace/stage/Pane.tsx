import { useEffect, useRef } from "react"
import { Columns2, Ellipsis, House, Plus } from "lucide-react"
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
import { useShellStore } from "@/shell/store"
import { EMPTY_LAYOUT, refKey, type Pane as PaneModel } from "../layout/model"
import { activeSlice, useLayoutStore } from "../layout/store"
import { closeOtherSurfaces, closeSurface } from "./close"
import { fitCount, slotCount, visibleIndexes } from "./fit"
import { PaneBody } from "./PaneBody"
import { Pill } from "./Pill"
import { MORE_VALUE, TabListPill } from "./TabList"
import { isDragSource } from "./use-stage-drop"
import { resolveDrop, type DropTarget } from "./resolve-drop"
import { usePickingLit } from "./picking"
import { resolveSurface } from "./surface"
import { useStripMetrics } from "./use-strip-metrics"

/**
 * One pane: the pill strip, its buttons and the active surface. A press inside makes it the default target pane.
 */
export function Pane({ pane, projectId }: { pane: PaneModel; projectId: string }) {
  const stripRef = useRef<HTMLDivElement>(null)
  const areaRef = useRef<HTMLDivElement>(null)
  const lit = usePickingLit(pane.id)
  const surfaces = pane.tabs.map((t) => resolveSurface(t.ref, projectId))
  const signature = pane.tabs.map((t) => refKey(t.ref)).join("|")
  const metrics = useStripMetrics(stripRef, signature, areaRef)

  const fit = metrics
    ? fitCount(metrics.width, metrics.pillWidths, metrics.chipWidth, metrics.gap)
    : pane.tabs.length
  const slots = Math.min(fit, slotCount(pane.tabs.length))
  const shown = visibleIndexes(pane.tabs.length, slots, pane.active)
  const hiddenIndexes = pane.tabs.map((_, i) => i).filter((i) => !shown.has(i))

  // The strip itself catches drops past the last pill; the single monitor in Stage resolves them.
  useEffect(() => {
    const list = areaRef.current
    if (!list) return
    const data: DropTarget = { type: "tail", paneId: pane.id }
    return combine(
      dropTargetForElements({
        element: list,
        canDrop: ({ source }) => isDragSource(source.data),
        getData: () => data,
      }),
      autoScrollForElements({ element: list }),
    )
  }, [pane.id])

  const activeSurface = surfaces[pane.active] ?? null
  const activeTab = pane.tabs[pane.active]
  // Same check as the palette's split commands: off for a sole tab and at the pane cap.
  const canSplitRight = useLayoutStore((s) => {
    const layout = activeSlice(s)?.history.present
    if (!layout || !activeTab) return false
    const target: DropTarget = { type: "edge", paneId: pane.id, edge: "right" }
    return resolveDrop(layout, { type: "pill", ref: activeTab.ref }, target, null) !== null
  })
  const closeAt = (i: number) => closeSurface(surfaces[i])
  const closeOthersAt = (i: number) =>
    closeOtherSurfaces(
      pane.tabs[i].ref,
      surfaces.filter((_, j) => j !== i && !pane.tabs[j].pinned),
    )

  return (
    <ShellCard
      data-pane={pane.id}
      data-target={lit ? "" : undefined}
      className={cn("h-full", lit && "ring-2 ring-inset ring-ring")}
      onPointerDownCapture={() => useLayoutStore.getState().touchPane(pane.id)}
      header={
        <ShellCardHeader
          data-tabstrip={pane.id}
          actions={
            <>
              <IconButton
                label="Split right"
                variant="muted"
                size="icon-xs"
                disabled={!canSplitRight}
                onClick={() =>
                  activeTab && useLayoutStore.getState().split(activeTab.ref, pane.id, "right")
                }
              >
                <Columns2 className="size-3.5" />
              </IconButton>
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
                <DropdownMenuContent variant="pop" align="end">
                  {activeTab && (
                    <DropdownMenuItem
                      onClick={() =>
                        useLayoutStore.getState().pin(activeTab.ref, !activeTab.pinned)
                      }
                    >
                      {activeTab.pinned ? "Unpin" : "Pin"}
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuSeparator />
                  <DropdownMenuItem disabled={!activeTab} onClick={() => closeAt(pane.active)}>
                    Close
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    disabled={pane.tabs.length <= 1}
                    onClick={() => closeOthersAt(pane.active)}
                  >
                    Close others
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </>
          }
        >
          <div ref={areaRef} className="flex min-w-0 flex-1 items-center gap-1">
            <Tabs
              value={activeTab ? refKey(activeTab.ref) : ""}
              onValueChange={(value) => {
                const tab = pane.tabs.find((t) => refKey(t.ref) === value)
                if (tab && value !== MORE_VALUE) useLayoutStore.getState().activate(tab.ref)
              }}
              className="min-w-0 gap-0"
            >
              <TabsList
                ref={stripRef}
                variant="pill"
                className="relative w-full min-w-0 justify-start overflow-clip"
              >
                {pane.tabs.map((tab, i) => (
                  <Pill
                    key={refKey(tab.ref)}
                    paneId={pane.id}
                    tab={tab}
                    surface={surfaces[i]}
                    index={i}
                    hidden={!shown.has(i)}
                    onlyTab={pane.tabs.length === 1}
                    onClose={() => closeAt(i)}
                    onCloseOthers={() => closeOthersAt(i)}
                  />
                ))}
                {hiddenIndexes.length > 0 && (
                  <TabListPill
                    paneId={pane.id}
                    tabs={pane.tabs}
                    surfaces={surfaces}
                    hidden={hiddenIndexes}
                    onClose={closeAt}
                  />
                )}
              </TabsList>
            </Tabs>
            <IconButton
              label="Add a tab to this pane"
              variant="muted"
              size="icon-xs"
              data-strip-aside=""
              onClick={() => useShellStore.getState().openPaletteFor(pane.id)}
            >
              <Plus className="size-3.5" />
            </IconButton>
          </div>
        </ShellCardHeader>
      }
    >
      {activeSurface && (
        <PaneBody
          paneId={pane.id}
          surface={activeSurface}
          onClose={() => closeSurface(activeSurface)}
          allow={(source, target) => {
            const layout = activeSlice(useLayoutStore.getState())?.history.present ?? EMPTY_LAYOUT
            return resolveDrop(layout, source, target, null) !== null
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
        label="Add a tab to this pane"
        variant="muted"
        size="icon-xs"
        onClick={() => useShellStore.getState().setPaletteOpen(true)}
      >
        <Plus className="size-3.5" />
      </IconButton>
    </ShellCardHeader>
  )
}
