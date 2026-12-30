import { Suspense, useEffect, useEffectEvent, useRef, useState } from "react"
import { dropTargetForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { QueryBoundary } from "@/components/QueryBoundary"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { TabProvider } from "../TabProvider"
import { Inspector, InspectorSheet } from "./Inspector"
import { useInspectorShowing } from "../window-fit"
import type { DragSource, DropTarget } from "./resolve-drop"
import { isDragSource } from "./use-stage-drop"
import type { ResolvedSurface } from "./surface"
import { MissingSurface, OwnerCheck, SurfaceContent } from "./SurfaceContent"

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
  if (!desc) return <MissingSurface surface={surface} onClose={onClose} />
  return (
    // Keyed by the surface: content never has to handle its artifact changing under it.
    <TabProvider key={surface.token} groupId={groupId} desc={desc}>
      <SurfaceRow groupId={groupId} surface={surface} gone={gone} onGone={onGone} sheet={sheet}>
        <SurfaceContent surface={surface} onClose={onClose} onGone={onGone} />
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
