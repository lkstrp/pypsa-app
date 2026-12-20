/**
 * The control row a tab-page section renders above its body. `children` is the left cluster, `end` an optional cluster pinned right.
 */
import type { ReactNode } from "react"
import { Separator } from "@/components/ui/separator"

export function Toolbar({ children, end }: { children?: ReactNode; end?: ReactNode }) {
  return (
    <div className="shrink-0 print:hidden">
      <div className="flex min-h-8 flex-wrap items-center gap-x-2 gap-y-1.5 px-3 py-1 text-xs text-muted-foreground">
        {children}
        {end && <div className="ml-auto flex flex-wrap items-center gap-2">{end}</div>}
      </div>
      <Separator />
    </div>
  )
}
