import { Suspense, useEffect, useRef, useState } from "react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { QueryBoundary } from "@/components/QueryBoundary"
import type { RequestFailure } from "@/lib/api/errors"
import { cn } from "@/lib/utils"
import { kindOf } from "../kinds"
import { TabProvider } from "../TabProvider"
import { PaneSkeleton } from "./PaneSkeleton"
import { PaneState } from "./PaneState"
import { regionAt, type Region } from "./fit"
import type { DragSource, DropTarget } from "./resolve-drop"
import { isDragSource } from "./use-stage-drop"
import { nounOf, type ResolvedSurface } from "./surface"

/** The pane body, doubling as the drop zone for the pane's edges and center. A tint previews the outcome. */
function BodyDropZone({
  paneId,
  children,
  allow,
}: {
  paneId: string
  children: React.ReactNode
  /** Whether dropping the dragged surface on this target changes anything; checked on hover. */
  allow: (source: DragSource, target: DropTarget) => boolean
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
      canDrop: ({ source }) => isDragSource(source.data),
      getData: ({ input, element }) => {
        const r = regionAt(input.clientX, input.clientY, element.getBoundingClientRect())
        return r === "center" ? { type: "center", paneId } : { type: "edge", paneId, edge: r }
      },
      onDrag: ({ self, source }) => {
        const d = self.data as DropTarget
        const next = (d.type === "edge" ? d.edge : "center") as Region
        setRegion(latest.current(source.data as DragSource, d) ? next : null)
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
            "pointer-events-none absolute z-overlay ring-2 ring-inset ring-primary/40 bg-primary/10",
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

/** The active surface, or the missing state when it cannot render. */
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
  const noun = nounOf(surface.renderer)
  const missing = (
    <PaneState
      kind="missing"
      noun={noun}
      token={surface.token}
      icon={surface.renderer?.Icon}
      onClose={onClose}
    />
  )
  if (!desc) return missing
  const Content = kindOf(desc).content
  const renderError = (error: RequestFailure, retry: () => void) => (
    <PaneState kind="error" noun={noun} error={error} onRetry={retry} />
  )
  return (
    // Keyed by the surface: content never has to handle its artifact changing under it.
    <TabProvider key={surface.token} paneId={paneId} desc={desc}>
      <QueryBoundary notFound={missing} renderError={renderError}>
        {/* The owner read can suspend too, so the skeleton covers it as well as the content. */}
        <Suspense fallback={<PaneSkeleton />}>
          <OwnerCheck surface={surface} placeholder={missing}>
            <QueryBoundary notFound={missing} renderError={renderError}>
              <Suspense fallback={<PaneSkeleton />}>
                <Content />
              </Suspense>
            </QueryBoundary>
          </OwnerCheck>
        </Suspense>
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

export function PaneBody({
  paneId,
  surface,
  onClose,
  allow,
}: {
  paneId: string
  surface: ResolvedSurface
  onClose: () => void
  allow: (source: DragSource, target: DropTarget) => boolean
}) {
  return (
    <BodyDropZone paneId={paneId} allow={allow}>
      <Surface paneId={paneId} surface={surface} onClose={onClose} />
    </BodyDropZone>
  )
}
