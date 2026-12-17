/**
 * On stage: a popover with a mini map of the layout and every open surface
 * listed under its pane. A click activates the surface and makes its pane the
 * target, which is how a small screen, showing one pane, switches panes.
 */
import type { ReactNode } from "react"
import { LayoutPanelLeft, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import {
  activeSlice,
  focusedPane,
  kindOf,
  useLayoutStore,
  type TabDescriptor,
  type TabKind,
} from "@/workspace"
import { listPanes, type Pane, type SurfaceRef } from "@/workspace/layout/model"
import { closeSurface } from "@/workspace/stage/close"
import { resolveSurface } from "@/workspace/stage/surface"
import { activateOnStage } from "./commands"
import { LayoutMiniMap } from "./LayoutMiniMap"

const ROW =
  "flex min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-1 text-left text-sm hover:bg-accent"

function Row({
  icon,
  name,
  onSelect,
  onClose,
}: {
  icon?: ReactNode
  name: string
  onSelect: () => void
  onClose: () => void
}) {
  return (
    <div className="flex items-center">
      <button type="button" className={ROW} onClick={onSelect}>
        {icon}
        <span className="truncate">{name}</span>
      </button>
      <IconButton label={`Close ${name}`} size="icon-xs" side="bottom" onClick={onClose}>
        <X className="size-3.5" />
      </IconButton>
    </div>
  )
}

/** A resolving surface's icon and name, in a component because the name is a hook. */
function ResolvedRow({
  desc,
  onSelect,
  onClose,
}: {
  desc: TabDescriptor
  onSelect: () => void
  onClose: () => void
}) {
  const kind = kindOf(desc) as TabKind<TabDescriptor>
  const name = kind.useName(desc)
  return (
    <Row
      icon={<kind.Icon className="size-3.5 shrink-0 opacity-60" />}
      name={name ?? "…"}
      onSelect={onSelect}
      onClose={onClose}
    />
  )
}

function SurfaceRow({ pane, surface }: { pane: Pane; surface: SurfaceRef }) {
  const projectId = useLayoutStore((s) => s.activeProjectId) ?? ""
  const { desc, token } = resolveSurface(surface, projectId)
  const select = () => activateOnStage(pane.id, surface)
  const close = () => closeSurface({ ref: surface, desc })
  return desc ? (
    <ResolvedRow desc={desc} onSelect={select} onClose={close} />
  ) : (
    <Row name={token} onSelect={select} onClose={close} />
  )
}

export function OnStage() {
  const layout = useLayoutStore((s) => activeSlice(s)?.history.present)
  const targetId = useLayoutStore((s) => focusedPane(s)?.id)
  const panes = layout ? listPanes(layout) : []

  return (
    <Popover>
      <PopoverTrigger
        render={<Button variant="ghost" size="sm" aria-label="On stage" title="On stage" />}
      >
        <LayoutPanelLeft className="size-4" />
        <span className="max-md:hidden">On stage</span>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-72 gap-2">
        {layout && <LayoutMiniMap layout={layout} targetId={targetId} />}
        {panes.map((pane, i) => (
          <div key={pane.id} role="group" aria-label={`Pane ${i + 1}`} className="flex flex-col">
            <div className="px-2 pb-0.5 text-xs text-muted-foreground">Pane {i + 1}</div>
            {pane.tabs.map((t) => (
              <SurfaceRow key={`${t.ref.kind}.${t.ref.id}`} pane={pane} surface={t.ref} />
            ))}
          </div>
        ))}
        {panes.every((p) => p.tabs.length === 0) && (
          <div className="px-2 text-muted-foreground">Nothing open</div>
        )}
      </PopoverContent>
    </Popover>
  )
}
