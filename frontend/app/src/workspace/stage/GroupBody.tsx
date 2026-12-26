import { Suspense, useEffect, useEffectEvent, useRef, useState } from "react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { QueryBoundary } from "@/components/QueryBoundary"
import type { RequestFailure } from "@/lib/api/errors"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { kindOf } from "../kinds"
import { TabProvider } from "../TabProvider"
import { Inspector, InspectorSheet } from "./Inspector"
import { useInspectorShowing } from "../window-fit"
import { PaneSkeleton } from "./PaneSkeleton"
import { PaneState } from "./PaneState"
import type { DragSource, DropTarget } from "./resolve-drop"
import { isDragSource } from "./use-stage-drop"
import { nounOf, type ResolvedSurface } from "./surface"

/** Whether the phone's inspector sheet is up. */
interface SheetState {
  open: boolean
  onClose: () => void
}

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
  gone,
  onGone,
  sheet,
}: {
  groupId: string
  surface: ResolvedSurface
  onClose: () => void
  gone: boolean
  onGone: () => void
  sheet: SheetState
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
  const kind = kindOf(desc)
  const Content = kind.content
  const renderError = (error: RequestFailure, retry: () => void) => (
    <PaneState kind="error" noun={noun} error={error} onRetry={retry} />
  )
  return (
    // Keyed by the surface: content never has to handle its artifact changing under it.
    <TabProvider key={surface.token} groupId={groupId} desc={desc}>
      <SurfaceRow groupId={groupId} surface={surface} gone={gone} onGone={onGone} sheet={sheet}>
        <QueryBoundary notFound={missing} onNotFound={onGone} renderError={renderError}>
          {/* The owner read can suspend too, so the skeleton covers it as well as the content. */}
          <Suspense fallback={<PaneSkeleton />}>
            <OwnerCheck surface={surface} placeholder={missing}>
              <QueryBoundary notFound={missing} onNotFound={onGone} renderError={renderError}>
                <Suspense fallback={<PaneSkeleton />}>
                  <Content />
                </Suspense>
              </QueryBoundary>
            </OwnerCheck>
          </Suspense>
        </QueryBoundary>
      </SurfaceRow>
    </TabProvider>
  )
}

/** The content beside its inspector column; the column goes once the content shows the missing state. */
function SurfaceRow({
  groupId,
  surface,
  gone,
  onGone,
  sheet,
  children,
}: {
  groupId: string
  surface: ResolvedSurface
  gone: boolean
  onGone: () => void
  sheet: SheetState
  children: React.ReactNode
}) {
  return (
    <div className="@container relative flex h-full min-h-0">
      <div className="relative h-full min-h-0 min-w-0 flex-1">{children}</div>
      {!gone && (
        // Only for a surface the content shows: another project's artifact gets no column,
        // and a failed read gets none either, since the content already shows the error.
        <QueryBoundary notFound={null} renderError={() => null}>
          <Suspense fallback={null}>
            <OwnerCheck surface={surface} placeholder={<ReportGone onGone={onGone} />}>
              <InspectorPane groupId={groupId} surface={surface} sheet={sheet} />
            </OwnerCheck>
          </Suspense>
        </QueryBoundary>
      )}
    </div>
  )
}

/**
 * The sheet on a phone, else the column for the focused group's tab with the flag set and room
 * or a request for it.
 */
function InspectorPane({
  groupId,
  surface,
  sheet,
}: {
  groupId: string
  surface: ResolvedSurface
  sheet: SheetState
}) {
  const mobile = useIsMobile()
  const showing = useInspectorShowing(groupId, surface.ref)
  const sections = surface.renderer?.inspector
  if (!sections?.length || !surface.desc) return null
  if (mobile) return <InspectorSheet desc={surface.desc} sections={sections} {...sheet} />
  if (!showing) return null
  return <Inspector desc={surface.desc} sections={sections} floating={showing === "floating"} />
}

/** Reports a foreign surface once, from an effect rather than during render. */
function ReportGone({ onGone }: { onGone: () => void }) {
  const report = useEffectEvent(onGone)
  useEffect(() => report(), [])
  return null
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
  gone,
  onGone,
  sheet,
}: {
  groupId: string
  surface: ResolvedSurface
  onClose: () => void
  allow: (source: DragSource, target: DropTarget) => boolean
  /** Whether the surface showed its missing state: no inspector column then. */
  gone: boolean
  onGone: () => void
  sheet: SheetState
}) {
  return (
    <BodyDropZone groupId={groupId} allow={allow}>
      <Surface
        groupId={groupId}
        surface={surface}
        onClose={onClose}
        gone={gone}
        onGone={onGone}
        sheet={sheet}
      />
    </BodyDropZone>
  )
}
