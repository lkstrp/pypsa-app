import type { CSSProperties } from "react"
import { cn } from "@/lib/utils"
import type { Layout, Node } from "@/workspace/layout/model"

function Box({ node, targetId }: { node: Node; targetId: string | undefined }) {
  if (node.type === "pane") {
    const target = node.id === targetId
    return (
      <div
        data-pane=""
        data-target={target ? "" : undefined}
        className={cn(
          "min-h-0 min-w-0 flex-1 rounded-sm bg-muted",
          target && "outline-2 -outline-offset-2 outline-primary",
        )}
      />
    )
  }
  return (
    <div className={cn("flex min-h-0 min-w-0 flex-1 gap-0.5", node.dir === "v" && "flex-col")}>
      {node.children.map((c) => (
        <div
          key={c.node.id}
          className="flex min-h-0 min-w-0 shrink grow-(--size) basis-0"
          style={{ "--size": c.size } as CSSProperties}
        >
          <Box node={c.node} targetId={targetId} />
        </div>
      ))}
    </div>
  )
}

/** The layout tree as nested flex boxes sized by percent, the target pane outlined. */
export function LayoutMiniMap({ layout, targetId }: { layout: Layout; targetId?: string }) {
  if (!layout.root) return null
  return (
    <div role="img" aria-label="Layout" className="flex h-16 w-full">
      <Box node={layout.root} targetId={targetId} />
    </div>
  )
}
