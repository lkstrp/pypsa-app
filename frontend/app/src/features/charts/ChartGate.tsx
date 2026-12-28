/** Holds a chart back until it nears the visible pane, so a long page only renders what is read. */
import { useEffect, useState, type CSSProperties, type ReactNode } from "react"
import { Skeleton } from "@/components/ui/skeleton"
import { PENDING_HEIGHT } from "./ChartView"
import { KeepContext, keptHeight } from "./kept-height"
import { holdGate } from "./print"

/** The pane that clips `node`, since `rootMargin` has no effect past a scroller nested in the root. */
function scrollingAncestor(node: Element): Element | null {
  for (let el = node.parentElement; el; el = el.parentElement) {
    const { overflowY } = getComputedStyle(el)
    if (overflowY === "auto" || overflowY === "scroll") return el
  }
  return null
}

export function ChartGate({
  keep,
  onOpen,
  children,
}: {
  /** Names the chart, so its placeholder has its drawn height when its page comes back. */
  keep?: string
  /** Called as the gate opens, for reads outside it that should wait too. Must be stable. */
  onOpen?: () => void
  children: ReactNode
}) {
  const [node, setNode] = useState<HTMLDivElement | null>(null)
  const [open, setOpen] = useState(false)

  useEffect(() => {
    if (open || !node) return
    const show = () => {
      setOpen(true)
      onOpen?.()
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) show()
      },
      { root: scrollingAncestor(node), rootMargin: "600px 0px" },
    )
    observer.observe(node)
    const release = holdGate(show)
    return () => {
      observer.disconnect()
      release()
    }
  }, [node, open, onOpen])

  if (open) return <KeepContext value={keep}>{children}</KeepContext>
  const height = keptHeight(keep) ?? PENDING_HEIGHT
  return (
    <Skeleton
      ref={setNode}
      variant="ground"
      className="h-(--pending-height)"
      style={{ "--pending-height": `${height}px` } as CSSProperties}
    />
  )
}
