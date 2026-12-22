/**
 * On stage: a popover, shown below md, listing every open surface under its
 * group. A click makes its group the target, which is how a phone switches groups.
 */
import type { ReactNode } from "react"
import { Layers, Pin, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Item } from "@/components/ui/item"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import {
  activeSlice,
  focusedGroup,
  kindOf,
  useLayoutStore,
  type TabDescriptor,
  type TabKind,
} from "@/workspace"
import type { Tab } from "@/workspace/layout/model"
import { closeSurface } from "@/workspace/stage/close"
import { resolveSurface } from "@/workspace/stage/surface"
import { activateOnStage } from "./commands"
import { groupTitles } from "./group-title"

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
    <Item variant="panel" className="group/surface-row flex-nowrap">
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

function SurfaceRow({ tab }: { tab: Tab }) {
  const surface = tab.ref
  const projectId = useLayoutStore((s) => s.activeProjectId) ?? ""
  const { desc, token } = resolveSurface(surface, projectId)
  const select = () => activateOnStage(surface)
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
  const targetId = useLayoutStore((s) => focusedGroup(s)?.id)
  const groups = layout?.groups ?? []
  const titles = groupTitles(groups.length)
  const surfaces = groups.reduce((n, g) => n + g.tabs.length, 0)

  return (
    <Popover>
      <PopoverTrigger render={<IconButton label="On stage" variant="bar" side="bottom" />}>
        <Layers className="size-4" />
      </PopoverTrigger>
      <PopoverContent
        variant="panel"
        align="end"
        sideOffset={0}
        anchor={stageEdge}
        className="w-75"
      >
        <div className="flex items-center justify-between px-3 pt-2.5 pb-1">
          <b className="font-semibold">On stage</b>
          <span className="text-xs text-muted-foreground">
            {groups.length} {groups.length === 1 ? "group" : "groups"} · {surfaces}{" "}
            {surfaces === 1 ? "surface" : "surfaces"}
          </span>
        </div>
        {groups.map((group, i) => (
          <div
            key={group.id}
            role="group"
            aria-label={`Group ${i + 1}`}
            className="flex flex-col px-1"
          >
            <div className="px-2 pt-2 pb-0.5 text-xs text-muted-foreground">
              {titles[i]}
              {group.id === targetId && " · focused"}
            </div>
            {group.tabs.map((t) => (
              <SurfaceRow key={`${t.ref.kind}.${t.ref.id}`} tab={t} />
            ))}
          </div>
        ))}
        {surfaces === 0 && <div className="px-3 py-2 text-muted-foreground">Nothing open</div>}
        <div className="h-1.5" />
      </PopoverContent>
    </Popover>
  )
}
