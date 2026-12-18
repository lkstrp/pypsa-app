/**
 * The scrolling middle of a long dialog. Header and footer stay put, and the
 * hairlines above and below show only while the content overflows.
 */
import { type ReactNode, useLayoutEffect, useRef, useState } from "react"
import { cn } from "@/lib/utils"
import { Surface } from "@/components/ui/surface"

export function DialogBody({ className, children }: { className?: string; children: ReactNode }) {
  const outer = useRef<HTMLDivElement>(null)
  const inner = useRef<HTMLDivElement>(null)
  const [overflow, setOverflow] = useState(false)

  useLayoutEffect(() => {
    const el = outer.current
    if (!el || !inner.current) return
    const check = () => setOverflow(el.scrollHeight > el.clientHeight + 1)
    const ro = new ResizeObserver(check)
    ro.observe(el)
    ro.observe(inner.current)
    check()
    return () => ro.disconnect()
  }, [])

  return (
    <Surface
      variant="edges"
      ref={outer}
      data-slot="dialog-body"
      data-overflow={overflow || undefined}
      className={cn("-mx-6 -my-2 min-h-0 flex-1 overflow-y-auto px-6 py-3", className)}
    >
      <div ref={inner} className="flex flex-col gap-4">
        {children}
      </div>
    </Surface>
  )
}
