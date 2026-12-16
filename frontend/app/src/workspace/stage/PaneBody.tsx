import { Suspense, useEffect, useRef, useState } from "react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { FileStack, Plus } from "lucide-react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Spinner } from "@/components/ui/spinner"
import { cn } from "@/lib/utils"
import { kindOf } from "../kinds"
import type { SurfaceRef } from "../layout/model"
import { PlaceholderSurface } from "../PlaceholderSurface"
import { TabProvider } from "../TabProvider"
import { regionAt, type Region } from "./fit"
import type { DragSource, DropTarget } from "./resolve-drop"
import type { ResolvedSurface } from "./surface"

/** The pane body, doubling as the drop zone for the pane's edges and center. A tint previews the outcome. */
function BodyDropZone({
  paneId,
  children,
  allow,
}: {
  paneId: string
  children: React.ReactNode
  /** Whether dropping the dragged surface on this target changes anything; checked on hover. */
  allow: (ref: SurfaceRef, target: DropTarget) => boolean
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [region, setRegion] = useState<Region | null>(null)
  const latest = useRef(allow)
  latest.current = allow

  useEffect(() => {
    const el = ref.current
    if (!el) return
    return dropTargetForElements({
      element: el,
      canDrop: ({ source }) => source.data.type === "pill",
      getData: ({ input, element }) => {
        const r = regionAt(input.clientX, input.clientY, element.getBoundingClientRect())
        return r === "center" ? { type: "center", paneId } : { type: "edge", paneId, edge: r }
      },
      onDrag: ({ self, source }) => {
        const d = self.data as DropTarget
        const next = (d.type === "edge" ? d.edge : "center") as Region
        setRegion(latest.current((source.data as DragSource).ref, d) ? next : null)
      },
      onDragLeave: () => setRegion(null),
      onDrop: () => setRegion(null),
    })
  }, [paneId])

  return (
    <div ref={ref} data-pane-drop={paneId} className="relative min-h-0 flex-1 overflow-hidden">
      <div className="isolate h-full min-h-0">{children}</div>
      {region && (
        <div
          data-drop-region={region}
          className={cn(
            "pointer-events-none absolute z-overlay border border-primary/40 bg-primary/10",
            region === "center" && "inset-0",
            region === "left" && "inset-y-0 left-0 w-1/2",
            region === "right" && "inset-y-0 right-0 w-1/2",
            region === "top" && "inset-x-0 top-0 h-1/2",
            region === "bottom" && "inset-x-0 bottom-0 h-1/2",
          )}
        />
      )}
    </div>
  )
}

/** The active surface rendered through its renderer, or the placeholder when it cannot be. */
function Surface({
  paneId,
  surface,
  onClose,
}: {
  paneId: string
  surface: ResolvedSurface
  onClose: () => void
}) {
  const { desc } = surface
  if (!desc) return <PlaceholderSurface token={surface.token} onClose={onClose} />
  const placeholder = <PlaceholderSurface token={surface.token} onClose={onClose} />
  const Content = kindOf(desc).content
  return (
    // Keyed by the surface: content never has to handle its artifact changing under it.
    <TabProvider key={surface.token} paneId={paneId} desc={desc}>
      <QueryBoundary notFound={placeholder}>
        <OwnerCheck surface={surface} placeholder={placeholder}>
          <QueryBoundary notFound={placeholder}>
            <Suspense fallback={<Spinner />}>
              <Content />
            </Suspense>
          </QueryBoundary>
        </OwnerCheck>
      </QueryBoundary>
    </TabProvider>
  )
}

/** A surface owned by another project renders the placeholder; it is never relocated. */
function OwnerCheck({
  surface,
  placeholder,
  children,
}: {
  surface: ResolvedSurface
  placeholder: React.ReactNode
  children: React.ReactNode
}) {
  const desc = surface.desc!
  const { projectId } = kindOf(desc).useOwner(desc)
  return projectId && projectId !== desc.projectId ? placeholder : children
}

export function EmptyPane() {
  return (
    <Empty className="h-full border-0 bg-editor">
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <FileStack />
        </EmptyMedia>
        <EmptyTitle>Nothing open here</EmptyTitle>
        <EmptyDescription>
          Press <Plus className="inline size-3.5" /> to open something in this pane.
        </EmptyDescription>
      </EmptyHeader>
    </Empty>
  )
}

export function PaneBody({
  paneId,
  surface,
  onClose,
  allow,
}: {
  paneId: string
  surface: ResolvedSurface | null
  onClose: () => void
  allow: (ref: SurfaceRef, target: DropTarget) => boolean
}) {
  return (
    <BodyDropZone paneId={paneId} allow={allow}>
      {surface ? <Surface paneId={paneId} surface={surface} onClose={onClose} /> : <EmptyPane />}
    </BodyDropZone>
  )
}
