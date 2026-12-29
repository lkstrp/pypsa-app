import { Suspense } from "react"
import { QueryBoundary } from "@/components/QueryBoundary"
import type { RequestFailure } from "@/lib/api/errors"
import { kindOf } from "../kinds"
import { PaneSkeleton } from "./PaneSkeleton"
import { PaneState } from "./PaneState"
import { nounOf, type ResolvedSurface } from "./surface"

/** A surface owned by another project renders the placeholder and is never relocated. */
export function OwnerCheck({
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

/** What stands in for a surface that is gone. */
export function MissingSurface({
  surface,
  onClose,
}: {
  surface: ResolvedSurface
  onClose: () => void
}) {
  return (
    <PaneState
      kind="missing"
      noun={nounOf(surface.renderer)}
      token={surface.token}
      icon={surface.renderer?.Icon}
      onClose={onClose}
    />
  )
}

/**
 * A surface's content behind its owner check, with its own missing and error states.
 * Renders inside the surface's `TabProvider`.
 */
export function SurfaceContent({
  surface,
  onClose,
  onGone,
}: {
  surface: ResolvedSurface
  onClose: () => void
  onGone?: () => void
}) {
  const missing = <MissingSurface surface={surface} onClose={onClose} />
  if (!surface.desc) return missing
  const Content = kindOf(surface.desc).content
  const renderError = (error: RequestFailure, retry: () => void) => (
    <PaneState kind="error" noun={nounOf(surface.renderer)} error={error} onRetry={retry} />
  )
  return (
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
  )
}
