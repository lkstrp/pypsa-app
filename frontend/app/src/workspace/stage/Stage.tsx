import { useEffect, useRef, useState, type ReactNode, type Ref } from "react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { useGroupRef } from "react-resizable-panels"
import { ResizableHandle, ResizablePanel, ResizablePanelGroup } from "@/components/ui/resizable"
import { cn } from "@/lib/utils"
import { useIsMobile } from "@/hooks/use-mobile"
import type { Node, Pane as PaneModel, Split } from "../layout/model"
import { ChatToggle } from "../ChatToggle"
import { activeSlice, useLayoutStore } from "../layout/store"
import { roundedSizes } from "./fit"
import { Pane } from "./Pane"
import { useStageDropMonitor } from "./use-stage-drop"

/** A gap between siblings: the resize handle, and a drop target that inserts a new pane there. */
function GapHandle({ splitId, index }: { splitId: string; index: number }) {
  const ref = useRef<HTMLDivElement>(null)
  const [over, setOver] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    return dropTargetForElements({
      element: el,
      canDrop: ({ source }) => source.data.type === "pill",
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
      className={cn(over && "bg-primary")}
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
export function Stage({ onSettled }: { onSettled?: () => void }) {
  useStageDropMonitor()
  const projectId = useLayoutStore((s) => s.activeProjectId)
  const layout = useLayoutStore((s) => activeSlice(s)?.history.present)
  const isMobile = useIsMobile()
  const settled = useRef(onSettled)
  settled.current = onSettled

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
  const root = layout?.root ?? EMPTY_PANE
  return (
    <div data-stage className="h-full min-h-0 min-w-0">
      <NodeView
        node={root}
        projectId={projectId}
        trailingId={topRightPane(root)}
        trailing={trailing}
      />
    </div>
  )
}
