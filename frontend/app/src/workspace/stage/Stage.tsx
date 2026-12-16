import { Suspense, useEffect, useRef, useState, type ReactNode, type Ref } from "react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { useGroupRef } from "react-resizable-panels"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { Spinner } from "@/components/ui/spinner"
import { cn } from "@/lib/utils"
import { useIsMobile } from "@/hooks/use-mobile"
import { findPane } from "../layout/model"
import type { Node, Pane as PaneModel, Split } from "../layout/model"
import { ChatToggle } from "../ChatToggle"
import { activeSlice, focusedPane, isStageEmpty, useLayoutStore } from "../layout/store"
import { roundedSizes } from "./fit"
import { Pane } from "./Pane"
import { usePicking } from "./picking"
import { isDragSource, useStageDropMonitor } from "./use-stage-drop"

/** A gap between siblings: the resize handle, and a drop target that inserts a new pane there. */
function GapHandle({ splitId, index }: { splitId: string; index: number }) {
  const ref = useRef<HTMLDivElement>(null)
  const [over, setOver] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    return dropTargetForElements({
      element: el,
      canDrop: ({ source }) => isDragSource(source.data),
      getData: () => ({ type: "gap", splitId, index }),
      onDragEnter: () => setOver(true),
      onDragLeave: () => setOver(false),
      onDrop: () => setOver(false),
    })
  }, [splitId, index])
  return (
    <ResizableHandle
      elementRef={ref as Ref<HTMLDivElement | null>}
      data-gap={`${splitId}:${index}`}
      className={cn(
        "w-(--stage-gap) bg-transparent hover:bg-transparent after:left-1/2 after:w-0.5 after:rounded-full hover:after:bg-primary data-[separator=active]:after:bg-primary aria-[orientation=horizontal]:h-(--stage-gap) aria-[orientation=horizontal]:after:h-0.5",
        over && "after:bg-primary",
      )}
    />
  )
}

/** The pane in the top right corner, which hosts the chat toggle. */
function topRightPane(node: Node): string {
  if (node.type === "pane") return node.id
  const child = node.dir === "h" ? node.children[node.children.length - 1] : node.children[0]
  return topRightPane(child.node)
}

interface ViewProps {
  projectId: string
  trailingId: string
  trailing: ReactNode
}

function SplitView({ split, ...view }: { split: Split } & ViewProps) {
  const groupRef = useGroupRef()
  const ids = split.children.map((c) => c.node.id)
  const sizes = split.children.map((c) => c.size)

  // Sizes from the store (undo, a link, the assistant) reach the library without remounting the panes.
  const sizesKey = sizes.join(",")
  useEffect(() => {
    const group = groupRef.current
    if (!group) return
    const current = group.getLayout()
    if (ids.some((id, i) => Math.round(current[id] ?? -1) !== sizes[i])) {
      group.setLayout(Object.fromEntries(ids.map((id, i) => [id, sizes[i]])))
    }
    // ids are covered by the group's key, sizes by sizesKey.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sizesKey, groupRef])

  return (
    <ResizablePanelGroup
      // Keyed by the split and its children: a changed child list starts from the stored sizes.
      key={`${split.id}:${ids.join(",")}`}
      groupRef={groupRef}
      orientation={split.dir === "h" ? "horizontal" : "vertical"}
      defaultLayout={Object.fromEntries(ids.map((id, i) => [id, sizes[i]]))}
      onLayoutChanged={(layout, meta) => {
        // Fires at drag end, never during a drag. Echoes of what the store just set are not user changes.
        if (meta?.isUserInteraction === false) return
        const next = roundedSizes(layout, ids)
        if (next) useLayoutStore.getState().resize(split.id, next)
      }}
    >
      {split.children.flatMap((child, i) => [
        ...(i > 0 ? [<GapHandle key={`gap-${child.node.id}`} splitId={split.id} index={i} />] : []),
        <ResizablePanel key={child.node.id} id={child.node.id} minSize="12%">
          <NodeView node={child.node} {...view} />
        </ResizablePanel>,
      ])}
    </ResizablePanelGroup>
  )
}

function NodeView({ node, ...view }: { node: Node } & ViewProps) {
  return node.type === "pane" ? (
    <Pane
      pane={node}
      projectId={view.projectId}
      trailing={node.id === view.trailingId ? view.trailing : undefined}
    />
  ) : (
    <SplitView split={node} {...view} />
  )
}

/** What an empty stage shows: one empty pane, whose plus opens the first surface. */
const EMPTY_PANE: PaneModel = { type: "pane", id: "p1", tabs: [], active: 0 }

/**
 * The layout tree as nested resizable panes. Reads the active project's layout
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
  empty?: ReactNode
}) {
  useStageDropMonitor()
  const projectId = useLayoutStore((s) => s.activeProjectId)
  const layout = useLayoutStore((s) => activeSlice(s)?.history.present)
  const isEmpty = useLayoutStore(isStageEmpty)
  const isMobile = useIsMobile()
  const targetPaneId = useLayoutStore((s) => focusedPane(s)?.id)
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

  // On desktop the chat toggle trails the top right pane's strip.
  const trailing = isMobile ? undefined : <ChatToggle />
  if (!projectId) return null
  const full = layout?.root ?? EMPTY_PANE
  // A small screen shows only the default target pane.
  const root = (isMobile && layout && targetPaneId && findPane(layout, targetPaneId)) || full
  return (
    <div ref={stageRef} data-stage className="h-full min-h-0 min-w-0 bg-ground">
      {isEmpty && empty ? (
        <div
          data-empty-stage
          data-target={picking ? "" : undefined}
          className={cn(
            "flex h-full flex-col overflow-hidden rounded-(--stage-radius) bg-editor",
            picking && "ring-2 ring-inset ring-primary/50",
          )}
        >
          {/* The card has no strip, so the chat toggle needs its own bar to stay reachable. */}
          {trailing && (
            <div className="flex h-9 shrink-0 items-center justify-end px-1.5 print:hidden">
              {trailing}
            </div>
          )}
          <div className="min-h-0 flex-1">
            {/* Home suspends, so it sits below the panels to keep them mounted. */}
            <Suspense fallback={<Spinner />}>{empty}</Suspense>
          </div>
        </div>
      ) : (
        <NodeView
          node={root}
          projectId={projectId}
          trailingId={topRightPane(root)}
          trailing={trailing}
        />
      )}
    </div>
  )
}
