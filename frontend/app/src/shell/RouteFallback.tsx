import { Spinner } from "@/components/ui/spinner"

/**
 * The fallback while a route chunk loads, plain ground with a late spinner and no page-shaped placeholders.
 */
export function RouteFallback() {
  return (
    <div className="flex min-h-0 flex-1">
      <Spinner delay={300} className="flex-1" />
    </div>
  )
}
