/** The row under the top bar: the page title on the left, the page's actions on the right. */
import type { ReactNode } from "react"

interface PageHeaderProps {
  title?: ReactNode
  children?: ReactNode
}

export function PageHeader({ title, children }: PageHeaderProps) {
  return (
    <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
      {title ? <h1 className="text-sm font-medium">{title}</h1> : <span />}
      <div className="flex items-center gap-2">{children}</div>
    </div>
  )
}
