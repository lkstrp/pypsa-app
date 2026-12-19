/**
 * On stage: a popover with a mini map of the layout and every open surface
 * listed under its pane. A click activates the surface and makes its pane the
 * target, which is how a small screen, showing one pane, switches panes.
 */
import type { ReactNode } from "react"
import { Layers, Pin, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Item } from "@/components/ui/item"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import {
  activeSlice,
  focusedPane,
  kindOf,
  useLayoutStore,
  type TabDescriptor,
  type TabKind,
} from "@/workspace"
import { listPanes, type Pane, type Tab } from "@/workspace/layout/model"
import { closeSurface } from "@/workspace/stage/close"
import { resolveSurface } from "@/workspace/stage/surface"
import { activateOnStage } from "./commands"
import { LayoutMiniMap } from "./LayoutMiniMap"
import { paneBoxes, paneTitles } from "./pane-title"

function Row({
  icon,
  name,
  tab,
  onSelect,
  onClose,
}: {
  icon?: ReactNode
  name: string
  tab: Tab
  onSelect: () => void
  onClose: () => void
}) {
  return (
    <Item variant="row" className="group/surface-row flex-nowrap">
      <button
        type="button"
        className="flex min-w-0 flex-1 items-center gap-2.25 text-left"
        onClick={onSelect}
      >
        {icon}
        <span className="flex-1 truncate">{name}</span>
        {tab.pinned && <Pin aria-label="Pinned" className="size-3 shrink-0 fill-current" />}
        {tab.byAssistant && (
          <span
            role="img"
            aria-label="Placed by the assistant"
            className="size-1.5 shrink-0 rounded-full bg-primary"
          />
        )}
      </button>
      <IconButton
        label={`Close ${name}`}
        size="icon-xs"
        side="bottom"
        onClick={onClose}
        className="-my-1 -mr-1.5 hidden group-focus-within/surface-row:inline-flex group-hover/surface-row:inline-flex"
      >
        <X className="size-3.5" />
      </IconButton>
    </Item>
  )
}

/** A resolving surface's icon and name, in a component because the name is a hook. */
function ResolvedRow({
  desc,
  tab,
  onSelect,
  onClose,
}: {
  desc: TabDescriptor
  tab: Tab
  onSelect: () => void
  onClose: () => void
}) {
  const kind = kindOf(desc) as TabKind<TabDescriptor>
  const name = kind.useName(desc)
  return (
    <Row
      icon={<kind.Icon className="size-3.5 shrink-0 opacity-60" />}
      name={name ?? "…"}
      tab={tab}
      onSelect={onSelect}
      onClose={onClose}
    />
  )
}

function SurfaceRow({ pane, tab }: { pane: Pane; tab: Tab }) {
  const surface = tab.ref
  const projectId = useLayoutStore((s) => s.activeProjectId) ?? ""
  const { desc, token } = resolveSurface(surface, projectId)
  const select = () => activateOnStage(pane.id, surface)
  const close = () => closeSurface({ ref: surface, desc })
  return desc ? (
    <ResolvedRow desc={desc} tab={tab} onSelect={select} onClose={close} />
  ) : (
    <Row name={token} tab={tab} onSelect={select} onClose={close} />
  )
}

/**
 * A virtual anchor: the stage's right edge, left of the assistant column, at
 * the title bar's bottom. The rect is read each time the popover positions.
 */
const stageEdge = {
  getBoundingClientRect: () => {
    const bar = document.querySelector('[data-slot="title-bar"]')?.getBoundingClientRect()
    const stage = document.getElementById("editor-area")?.getBoundingClientRect()
    const right = stage?.right ?? bar?.right ?? window.innerWidth
    return new DOMRect(right, bar?.top ?? 0, 0, bar?.height ?? 40)
  },
}

export function OnStage() {
  const layout = useLayoutStore((s) => activeSlice(s)?.history.present)
  const targetId = useLayoutStore((s) => focusedPane(s)?.id)
  const panes = layout ? listPanes(layout) : []
  const boxes = layout ? paneBoxes(layout) : new Map()
  const titles = new Map(
    [...boxes.keys()].map((id, i) => [id, paneTitles([...boxes.values()])[i]] as const),
  )
  const surfaces = panes.reduce((n, p) => n + p.tabs.length, 0)

  return (
    <Popover>
      <PopoverTrigger render={<IconButton label="On stage" variant="bar" side="bottom" />}>
        <Layers className="size-4" />
      </PopoverTrigger>
      <PopoverContent variant="pop" align="end" sideOffset={0} anchor={stageEdge} className="w-75">
        <div className="flex items-center justify-between px-3 pt-2.5 pb-1">
          <b className="font-semibold">On stage</b>
          <span className="text-xs text-muted-foreground">
            {panes.length} {panes.length === 1 ? "pane" : "panes"} · {surfaces}{" "}
            {surfaces === 1 ? "surface" : "surfaces"}
          </span>
        </div>
        {layout && <LayoutMiniMap layout={layout} targetId={targetId} />}
        {panes.map((pane, i) => (
          <div key={pane.id} role="group" aria-label={`Pane ${i + 1}`} className="flex flex-col">
            <div className="px-3 pt-2 pb-0.5 text-xs text-muted-foreground">
              {titles.get(pane.id)}
              {pane.id === targetId && " · focused"}
            </div>
            {pane.tabs.map((t) => (
              <SurfaceRow key={`${t.ref.kind}.${t.ref.id}`} pane={pane} tab={t} />
            ))}
          </div>
        ))}
        {surfaces === 0 && <div className="px-3 py-2 text-muted-foreground">Nothing open</div>}
        <div className="h-1.5" />
      </PopoverContent>
    </Popover>
  )
}
