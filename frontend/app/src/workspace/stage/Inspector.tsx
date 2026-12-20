import { Suspense } from "react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Surface } from "@/components/ui/surface"
import type { TabDescriptor } from "../kinds"
import type { TabKind } from "../types"
import { PaneSkeleton } from "./PaneSkeleton"

/** The focused group's right column of kind sections, each in its own boundaries. */
export function Inspector({
  desc,
  sections,
}: {
  desc: TabDescriptor
  sections: TabKind["inspector"]
}) {
  return (
    <Surface
      variant="rail"
      render={<aside />}
      data-testid="inspector"
      aria-label="Inspector"
      // Below @3xl it overlays the content's right edge instead of squeezing it.
      className="absolute inset-y-0 right-0 z-sticky flex w-76 max-w-full flex-col overflow-y-auto bg-inspector @3xl:static @3xl:z-auto @3xl:shrink-0"
    >
      {sections.map((section) => {
        const Section = section.component
        return (
          <Surface key={section.id} variant="rule" render={<section />} className="px-4 py-3.5">
            <h2 className="mb-2 text-2xs font-medium text-muted-foreground">{section.label}</h2>
            {/* The content shows the tab's missing state; a section never shows the router's not-found page. */}
            <QueryBoundary notFound={null}>
              <Suspense fallback={<PaneSkeleton />}>
                <Section desc={desc} />
              </Suspense>
            </QueryBoundary>
          </Surface>
        )
      })}
    </Surface>
  )
}
