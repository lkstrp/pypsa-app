import { Suspense, useEffect, useEffectEvent, type CSSProperties } from "react"
import { X } from "lucide-react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Button } from "@/components/ui/button"
import { Sheet, SheetClose, SheetContent, SheetTitle } from "@/components/ui/sheet"
import { Surface } from "@/components/ui/surface"
import { SHELL } from "@/lib/shell-dimensions"
import { cn } from "@/lib/utils"
import type { TabDescriptor } from "../kinds"
import type { TabKind } from "../types"
import { PaneSkeleton } from "./PaneSkeleton"

/** The focused group's right column of kind sections, each in its own boundaries. */
export function Inspector({
  desc,
  sections,
  floating,
}: {
  desc: TabDescriptor
  sections: TabKind["inspector"]
  /** Opened over the content, whatever the group's width. */
  floating: boolean
}) {
  return (
    <Surface
      variant="rail"
      render={<aside />}
      data-testid="inspector"
      aria-label="Inspector"
      // Below @beside it overlays the content's right edge instead of squeezing it.
      className={cn(
        "absolute inset-y-0 right-0 z-sticky flex w-(--inspector-width) max-w-full flex-col overflow-y-auto bg-inspector",
        !floating && "@beside:static @beside:z-auto @beside:shrink-0",
      )}
      style={{ "--inspector-width": `${SHELL.inspector}px` } as CSSProperties}
    >
      <InspectorSections desc={desc} sections={sections} />
    </Surface>
  )
}

/** The inspector on a phone: the column's sections as a bottom sheet over the content. */
export function InspectorSheet({
  desc,
  sections,
  open,
  onClose,
}: {
  desc: TabDescriptor
  sections: TabKind["inspector"]
  open: boolean
  onClose: () => void
}) {
  // A tab switch unmounts this and a hidden Activity runs the cleanup, but may leave the portal up.
  const close = useEffectEvent(onClose)
  useEffect(() => () => close(), [])
  return (
    <Sheet open={open} onOpenChange={(next) => !next && onClose()}>
      <SheetContent
        side="bottom"
        variant="card"
        showCloseButton={false}
        className="max-h-3/4 bg-inspector max-md:[&_button]:min-h-11 max-md:[&_input]:min-h-11"
      >
        <Surface
          variant="rule"
          className="flex shrink-0 items-center justify-between py-1 pr-1 pl-4"
        >
          <SheetTitle className="text-sm">Inspector</SheetTitle>
          <SheetClose
            render={<Button aria-label="Close" variant="muted" size="icon-sm" />}
            className="max-md:size-11"
          >
            <X />
          </SheetClose>
        </Surface>
        <div className="min-h-0 overflow-y-auto">
          <InspectorSections desc={desc} sections={sections} onJump={onClose} />
        </div>
      </SheetContent>
    </Sheet>
  )
}

function InspectorSections({
  desc,
  sections,
  onJump,
}: {
  desc: TabDescriptor
  sections: TabKind["inspector"]
  onJump?: () => void
}) {
  return sections.map((section) => {
    const Section = section.component
    return (
      <Surface key={section.id} variant="rule" render={<section />} className="px-4 py-3.5">
        <h2 className="mb-2 text-2xs font-medium text-muted-foreground">{section.label}</h2>
        {/* A section never shows the router's not-found page, the content shows the missing state. */}
        <QueryBoundary notFound={null}>
          <Suspense fallback={<PaneSkeleton />}>
            <Section desc={desc} onJump={onJump} />
          </Suspense>
        </QueryBoundary>
      </Surface>
    )
  })
}
