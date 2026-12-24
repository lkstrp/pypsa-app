/** A label/value list: every list shares one label column, wide enough for the longest label ("Your role"). */
import type { ReactNode } from "react"
import { cn } from "@/lib/utils"

export function PropertyList({ className, ...props }: React.ComponentProps<"dl">) {
  return (
    <dl
      data-slot="property-list"
      className={cn("grid grid-cols-properties gap-x-6 gap-y-1.5 text-xs", className)}
      {...props}
    />
  )
}

export function PropertyRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 truncate">{children}</dd>
    </>
  )
}
