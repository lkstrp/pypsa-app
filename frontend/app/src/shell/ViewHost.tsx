/** Mounts a view behind its own boundaries, beside the rail or in the phone's drawer. */
import { Suspense, type ReactNode } from "react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Spinner } from "@/components/ui/spinner"
import { ViewPanel } from "@/components/view-panel"
import type { ViewDef, ViewProps } from "./views"

export function ViewHost({ view, ...props }: ViewProps & { view: ViewDef }) {
  const View = view.component
  // A stand-in keeps the title and Close while the view loads or has failed.
  const frame = (body: ReactNode) => (
    <ViewPanel title={view.name} onClose={props.onClose}>
      {body}
    </ViewPanel>
  )
  const key = `${props.projectId}:${view.id}`
  return (
    <QueryBoundary key={key} resetKey={key} notFound={null} frame={frame}>
      <Suspense fallback={frame(<Spinner />)}>
        <View {...props} />
      </Suspense>
    </QueryBoundary>
  )
}
