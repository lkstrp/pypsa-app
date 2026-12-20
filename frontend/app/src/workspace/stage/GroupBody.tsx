import { Suspense, useEffect, useRef, useState } from "react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { QueryBoundary } from "@/components/QueryBoundary"
import type { RequestFailure } from "@/lib/api/errors"
import { kindOf } from "../kinds"
import { TabProvider } from "../TabProvider"
import { PaneSkeleton } from "./PaneSkeleton"
import { PaneState } from "./PaneState"
import type { DragSource, DropTarget } from "./resolve-drop"
import { isDragSource } from "./use-stage-drop"
import { nounOf, type ResolvedSurface } from "./surface"

/** The group body, doubling as the drop zone that appends a dragged surface. A tint previews the outcome. */
function BodyDropZone({
  groupId,
  children,
  allow,
}: {
  groupId: string
  children: React.ReactNode
  /** Whether dropping the dragged surface on this target changes anything; checked on hover. */
  allow: (source: DragSource, target: DropTarget) => boolean
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [over, setOver] = useState(false)
  const latest = useRef(allow)
  latest.current = allow

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const target: DropTarget = { type: "center", groupId }
    return dropTargetForElements({
      element: el,
      canDrop: ({ source }) => isDragSource(source.data),
      getData: () => target,
      onDrag: ({ source }) => setOver(latest.current(source.data as DragSource, target)),
      onDragLeave: () => setOver(false),
      onDrop: () => setOver(false),
    })
  }, [groupId])

  return (
    <div ref={ref} data-group-drop={groupId} className="relative min-h-0 flex-1 overflow-hidden">
      <div className="isolate h-full min-h-0">{children}</div>
      {over && (
        <div className="pointer-events-none absolute inset-0 z-overlay ring-2 ring-inset ring-primary/40 bg-primary/10" />
      )}
    </div>
  )
}

/** The active surface, or the missing state when it cannot render. */
function Surface({
  groupId,
  surface,
  onClose,
}: {
  groupId: string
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
    <TabProvider key={surface.token} groupId={groupId} desc={desc}>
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

export function GroupBody({
  groupId,
  surface,
  onClose,
  allow,
}: {
  groupId: string
  surface: ResolvedSurface
  onClose: () => void
  allow: (source: DragSource, target: DropTarget) => boolean
}) {
  return (
    <BodyDropZone groupId={groupId} allow={allow}>
      <Surface groupId={groupId} surface={surface} onClose={onClose} />
    </BodyDropZone>
  )
}
