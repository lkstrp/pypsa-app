import { Skeleton } from "@/components/ui/skeleton"

/** What a pane shows, at once, while its surface loads: a title, a subtitle and body lines. */
export function PaneSkeleton() {
  return (
    <div data-pane-skeleton aria-busy="true" className="flex flex-col gap-2.5 p-4">
      <Skeleton className="h-4.5 w-3/5" />
      <Skeleton className="h-3 w-1/3" />
      <Skeleton className="mt-2 h-3 w-11/12" />
      <Skeleton className="h-3 w-11/12" />
      <Skeleton className="h-3 w-2/3" />
      <Skeleton shape="block" className="mt-2 h-32 w-full" />
      <Skeleton className="h-3 w-5/6" />
    </div>
  )
}
