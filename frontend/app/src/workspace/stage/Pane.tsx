import { useEffect, useRef } from "react"
import { Plus } from "lucide-react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { autoScrollForElements } from "@atlaskit/pragmatic-drag-and-drop-auto-scroll/element"
import { combine } from "@atlaskit/pragmatic-drag-and-drop/combine"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { cn } from "@/lib/utils"
import { IconButton } from "@/components/icon-button"
import { useShellStore } from "@/shell/store"
import { EMPTY_LAYOUT, refKey, type Pane as PaneModel } from "../layout/model"
import { activeSlice, useLayoutStore } from "../layout/store"
import { markInteraction } from "./in-use"
import { closeOtherSurfaces, closeSurface } from "./close"
import { fitCount, visibleIndexes } from "./fit"
import { PaneBody } from "./PaneBody"
import { Pill, SurfaceName } from "./Pill"
import { isDragSource } from "./use-stage-drop"
import { resolveDrop, type DropTarget } from "./resolve-drop"
import { usePickingLit } from "./picking"
import { resolveSurface } from "./surface"
import { useStripMetrics } from "./use-strip-metrics"

/**
 * One pane: the pill strip with the "N more" chip and a plus, and the active
 * surface below. A press anywhere inside makes this the default target pane.
 */
export function Pane({ pane, projectId }: { pane: PaneModel; projectId: string }) {
  const stripRef = useRef<HTMLDivElement>(null)
  const lit = usePickingLit(pane.id)
  const surfaces = pane.tabs.map((t) => resolveSurface(t.ref, projectId))
  const signature = pane.tabs.map((t) => refKey(t.ref)).join("|")
  const metrics = useStripMetrics(stripRef, signature)

  const fit = metrics
    ? fitCount(metrics.width, metrics.pillWidths, metrics.chipWidth, metrics.gap)
    : pane.tabs.length
  const shown = visibleIndexes(pane.tabs.length, fit, pane.active)
  const hiddenIndexes = pane.tabs.map((_, i) => i).filter((i) => !shown.has(i))

  // The strip itself catches drops past the last pill; the single monitor in Stage resolves them.
  useEffect(() => {
    const list = stripRef.current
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
  const closeAt = (i: number) => closeSurface(surfaces[i])
  const closeOthersAt = (i: number) =>
    closeOtherSurfaces(
      pane.tabs[i].ref,
      surfaces.filter((_, j) => j !== i && !pane.tabs[j].pinned),
    )

  // The assistant holds back changes to the pane the user is working in.
  const markShown = () => markInteraction(projectId, pane.id)

  return (
    <div
      data-pane={pane.id}
      data-target={lit ? "" : undefined}
      className={cn(
        "flex h-full flex-col overflow-hidden rounded-(--radius-surface) bg-editor",
        lit && "ring-2 ring-inset ring-primary/50",
      )}
      onPointerDownCapture={() => {
        useLayoutStore.getState().touchPane(pane.id)
        markShown()
      }}
      onKeyDownCapture={markShown}
      onWheelCapture={markShown}
      onPointerMoveCapture={(e) => e.buttons !== 0 && markShown()}
    >
      <div
        data-tabstrip={pane.id}
        className="flex h-9 shrink-0 items-center gap-1 border-b border-chrome-border bg-chrome px-1.5 print:hidden"
      >
        <div
          ref={stripRef}
          role="tablist"
          className="relative flex min-w-0 flex-1 items-center gap-1 overflow-hidden"
        >
          {pane.tabs.map((tab, i) => (
            <Pill
              key={refKey(tab.ref)}
              paneId={pane.id}
              tab={tab}
              surface={surfaces[i]}
              index={i}
              active={i === pane.active}
              hidden={!shown.has(i)}
              onlyTab={pane.tabs.length === 1}
              onClose={() => closeAt(i)}
              onCloseOthers={() => closeOthersAt(i)}
            />
          ))}
          {hiddenIndexes.length > 0 && (
            <DropdownMenu>
              <DropdownMenuTrigger
                render={<Button data-chip variant="ghost" size="sm" className="shrink-0" />}
              >
                {hiddenIndexes.length} more
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {hiddenIndexes.map((i) => (
                  <DropdownMenuItem
                    key={refKey(pane.tabs[i].ref)}
                    onClick={() => useLayoutStore.getState().activate(pane.tabs[i].ref)}
                  >
                    <SurfaceName surface={surfaces[i]} />
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
        <IconButton
          label="Open in this pane"
          size="icon-xs"
          onClick={() => useShellStore.getState().openPaletteFor(pane.id)}
        >
          <Plus className="size-3.5" />
        </IconButton>
      </div>
      <PaneBody
        paneId={pane.id}
        surface={activeSurface}
        onClose={() => activeSurface && closeSurface(activeSurface)}
        allow={(source, target) => {
          const layout = activeSlice(useLayoutStore.getState())?.history.present ?? EMPTY_LAYOUT
          return resolveDrop(layout, source, target, null) !== null
        }}
      />
    </div>
  )
}
