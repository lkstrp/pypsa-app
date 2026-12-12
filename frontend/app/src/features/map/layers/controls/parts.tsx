/** Small pieces the layer controls share. */
import { useId, type ReactNode } from "react"

/** A label over a fixed-width column and its control filling the rest, so controls share their left edge. */
export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center gap-2 text-xs">
      <span className="w-20 shrink-0">{label}</span>
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  )
}

/** A small section label over its fields. */
export function Section({ title, children }: { title: string; children: ReactNode }) {
  const id = useId()
  return (
    <section aria-labelledby={id} className="flex flex-col gap-1.5">
      <h3 id={id} className="text-xs font-medium text-muted-foreground">
        {title}
      </h3>
      {children}
    </section>
  )
}
