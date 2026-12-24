import { Suspense, useEffect, useRef, useState, type ReactNode } from "react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { useGroupRef } from "react-resizable-panels"
import { ShellCard, ShellCardBody } from "@/components/ui/shell-card"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { Spinner } from "@/components/ui/spinner"
import { cn } from "@/lib/utils"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { findGroup } from "../layout/model"
import type { Group as GroupModel, Side } from "../layout/model"
import { activeSlice, focusedGroup, isStageEmpty, useLayoutStore } from "../layout/store"
import { Surface } from "@/components/ui/surface"
import { roundedSizes } from "./fit"
import { EmptyStageHeader, Group } from "./Group"
import { usePicking } from "./picking"
import { resolveDrop, type DropTarget } from "./resolve-drop"
import { isDragSource, useDragSource, useStageDropMonitor } from "./use-stage-drop"

/** The narrowest a group may be dragged to. */
const MIN_GROUP_PX = 240

/**
 * The strip along a workspace edge that a dragged surface drops on to open a new group there.
 * It starts below the tab strips (`ShellCardHeader` is `h-10.5`), so it never covers a pill.
 */
function EdgeDropZone({ side }: { side: Side }) {
  const ref = useRef<HTMLDivElement>(null)
  const [over, setOver] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const target: DropTarget = { type: "edge", side }
    return dropTargetForElements({
      element: el,
      canDrop: ({ source }) => isDragSource(source.data),
      getData: () => target,
      onDragEnter: () => setOver(true),
      onDragLeave: () => setOver(false),
      onDrop: () => setOver(false),
    })
  }, [side])
  return (
    <Surface
      variant="drop"
      ref={ref}
      data-workspace-edge={side}
      className={cn(
        "absolute top-10.5 bottom-0 z-overlay w-12 border-primary/40 transition-colors",
        side === "left" ? "left-0" : "right-0",
        over ? "bg-primary/20" : "bg-primary/5",
      )}
    />
  )
}

/** The edges a drag in flight may open a group at: none outside a drag, none past the cap. */
function EdgeZones() {
  const source = useDragSource()
  const layout = useLayoutStore((s) => activeSlice(s)?.history.present)
  const max = useLayoutStore((s) => s.frame.maxGroups)
  if (!source || !layout) return null
  return (["left", "right"] as const).map((side) =>
    resolveDrop(layout, source, { type: "edge", side }, max) ? (
      <EdgeDropZone key={side} side={side} />
    ) : null,
  )
}

/** One card per group in a horizontal resizable row; a release writes the whole-percent sizes. */
function GroupRow({ groups, projectId }: { groups: GroupModel[]; projectId: string }) {
  const groupRef = useGroupRef()
  const ids = groups.map((g) => g.id)
  const sizes = groups.map((g) => g.size)

  const sizesKey = sizes.join(",")
  useEffect(() => {
    const row = groupRef.current
    if (!row) return
    const current = row.getLayout()
    if (ids.some((id, i) => Math.round(current[id] ?? -1) !== sizes[i])) {
      row.setLayout(Object.fromEntries(ids.map((id, i) => [id, sizes[i]])))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sizesKey, groupRef])

  return (
    <ResizablePanelGroup
      // Keyed by the ids, so a changed group count starts from the stored sizes.
      key={ids.join(",")}
      groupRef={groupRef}
      orientation="horizontal"
      className="overflow-card!"
      defaultLayout={Object.fromEntries(ids.map((id, i) => [id, sizes[i]]))}
      onLayoutChanged={(layout, meta) => {
        // Fires at drag end, never during a drag. Echoes of what the store just set are not user changes.
        if (meta?.isUserInteraction === false) return
        const next = roundedSizes(layout, ids)
        if (next) useLayoutStore.getState().resize(next)
      }}
    >
      {groups.flatMap((group, i) => [
        ...(i > 0
          ? [
              <ResizableHandle
                key={`handle-${group.id}`}
                className="w-(--stage-gap) bg-transparent hover:bg-transparent after:left-1/2 after:w-0.5 after:rounded-full hover:after:bg-primary data-[separator=active]:after:bg-primary"
              />,
            ]
          : []),
        <ResizablePanel
          key={group.id}
          id={group.id}
          minSize={`${MIN_GROUP_PX}px`}
          className="overflow-card!"
        >
          <Group group={group} index={i + 1} last={i === groups.length - 1} projectId={projectId} />
        </ResizablePanel>,
      ])}
    </ResizablePanelGroup>
  )
}

/**
 * The groups as one resizable row of cards. Reads the active project's layout
 * from the layout store. A drag end dispatches `resize` with whole-percent sizes.
 *
 * `onSettled` fires two animation frames after the layout last changed, once the panel groups have measured.
 */
export function Stage({
  onSettled,
  empty,
}: {
  onSettled?: () => void
  /** Filled into one card while the stage holds no tab. */
  empty: ReactNode
}) {
  useStageDropMonitor()
  const projectId = useLayoutStore((s) => s.activeProjectId)
  const layout = useLayoutStore((s) => activeSlice(s)?.history.present)
  const isEmpty = useLayoutStore(isStageEmpty)
  const isMobile = useIsMobile()
  const targetGroupId = useLayoutStore((s) => focusedGroup(s)?.id)
  const picking = usePicking()
  const stageRef = useRef<HTMLDivElement>(null)
  const settled = useRef(onSettled)
  settled.current = onSettled

  // The empty stage takes a dropped library entry as its first tab.
  useEffect(() => {
    const el = stageRef.current
    if (!el) return
    return dropTargetForElements({
      element: el,
      canDrop: ({ source }) => isDragSource(source.data),
      getData: () => ({ type: "stage" }),
    })
  }, [projectId])

  useEffect(() => {
    let second = 0
    const first = requestAnimationFrame(() => {
      second = requestAnimationFrame(() => settled.current?.())
    })
    return () => {
      cancelAnimationFrame(first)
      cancelAnimationFrame(second)
    }
  }, [layout])

  useEffect(() => {
    const el = stageRef.current
    if (!el) return
    const observer = new ResizeObserver(([entry]) => {
      if (entry) useLayoutStore.getState().setStageWidth(Math.round(entry.contentRect.width))
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [projectId])

  if (!projectId) return null
  const groups = layout
    ? isMobile && targetGroupId && findGroup(layout, targetGroupId)
      ? [findGroup(layout, targetGroupId)!]
      : layout.groups
    : []
  return (
    <div ref={stageRef} data-stage className="relative h-full min-h-0 min-w-0">
      {isEmpty || groups.length === 0 ? (
        <ShellCard
          header={<EmptyStageHeader />}
          data-empty-stage
          data-target={picking ? "" : undefined}
          className={cn("h-full", picking && "ring-2 ring-inset ring-ring")}
        >
          <ShellCardBody>
            {/* Home suspends, so it sits below the panels to keep them mounted. */}
            <Suspense fallback={<Spinner />}>{empty}</Suspense>
          </ShellCardBody>
        </ShellCard>
      ) : (
        <>
          {groups.length === 1 ? (
            <Group
              group={groups[0]}
              // Below md only the target group shows, under its own number.
              index={layout!.groups.indexOf(groups[0]) + 1}
              last={groups[0] === layout!.groups.at(-1)}
              projectId={projectId}
            />
          ) : (
            <GroupRow groups={groups} projectId={projectId} />
          )}
          <EdgeZones />
        </>
      )}
    </div>
  )
}
