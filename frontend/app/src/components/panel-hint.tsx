import type { ReactNode } from "react"
import { Separator } from "@/components/ui/separator"

/** The muted hint under a panel's list, set off by a separator. */
export function PanelHint({ children }: { children: ReactNode }) {
  return (
    <>
      <Separator />
      <p className="shrink-0 px-3 py-2 text-2xs text-muted-foreground">{children}</p>
    </>
  )
}
