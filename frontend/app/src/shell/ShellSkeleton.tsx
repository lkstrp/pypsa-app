import { Card } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import { PaneSkeleton } from "@/workspace"

/** The fallback while a route chunk loads. */
export function ShellSkeleton() {
  return (
    <div className="flex min-h-0 flex-1 flex-col px-(--stage-gap) pb-(--stage-gap)">
      <Card variant="surface" className="min-h-0 flex-1 gap-0 py-0" aria-busy="true">
        <div className="flex h-9.5 shrink-0 items-center gap-1 px-1.5">
          <Skeleton shape="pill" className="h-5.5 w-37.5" />
          <Skeleton shape="pill" className="h-5.5 w-24" />
        </div>
        <PaneSkeleton />
      </Card>
    </div>
  )
}
