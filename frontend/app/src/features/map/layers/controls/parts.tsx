/** Small pieces the layer controls share. */
import { useId, type ReactNode } from "react"
import { FieldLabel } from "@/components/ui/field"

const ROW = "flex items-center gap-2 text-xs"
const LABEL = "w-20 shrink-0 text-xs font-normal"

/** A label over a fixed-width column with its control beside it, `group` labels several inputs. */
export function Field({
  label,
  group,
  stacked,
  children,
}: {
  label: string
  group?: boolean
  /** Puts the label above the control, for a control too wide for the column beside it. */
  stacked?: boolean
  children: ReactNode | ((id: string) => ReactNode)
}) {
  const id = useId()
  const row = stacked ? "flex flex-col items-stretch gap-1.5 text-xs" : ROW
  const labelClass = stacked ? "text-xs font-normal" : LABEL
  if (group)
    return (
      <div role="group" aria-labelledby={id} className={row}>
        <span id={id} className={labelClass}>
          {label}
        </span>
        <div className="min-w-0 flex-1">{children as ReactNode}</div>
      </div>
    )
  return (
    <div className={row}>
      <FieldLabel htmlFor={id} className={labelClass}>
        {label}
      </FieldLabel>
      <div className="min-w-0 flex-1">
        {typeof children === "function" ? children(id) : children}
      </div>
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
