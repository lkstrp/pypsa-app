/** Mounts a view behind its own boundaries, beside the rail or in the sheet below `md`. */
import { Suspense, type ReactNode } from "react"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Sheet, SheetContent } from "@/components/ui/sheet"
import { Spinner } from "@/components/ui/spinner"
import { ViewPanel } from "@/components/view-panel"
import { usePageScope } from "./scope"
import { useShellStore } from "./store"
import { VIEWS, type ViewDef, type ViewProps } from "./views"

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

export function ViewSheet() {
  const scope = usePageScope()
  const sheetView = useShellStore((s) => s.sheetView)
  const setSheetView = useShellStore((s) => s.setSheetView)
  const view = VIEWS.find((v) => v.id === sheetView)
  if (scope.kind !== "project" || !view) return null
  const close = () => setSheetView(null)
  return (
    <Sheet open onOpenChange={(open) => !open && close()}>
      <SheetContent side="left" showCloseButton={false} aria-label={view.name} className="gap-0">
        <ViewHost projectId={scope.projectId} view={view} onClose={close} onPick={close} />
      </SheetContent>
    </Sheet>
  )
}
