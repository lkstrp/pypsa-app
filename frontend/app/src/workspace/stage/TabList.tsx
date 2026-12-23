import { useState } from "react"
import { ChevronDown, Pin, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Item } from "@/components/ui/item"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Separator } from "@/components/ui/separator"
import { TabsTrigger } from "@/components/ui/tabs"
import { tabKey } from "../codec"
import { useHighlight } from "../highlight"
import { kindOf, type TabDescriptor } from "../kinds"
import { refKey, type Tab } from "../layout/model"
import { useLayoutStore } from "../layout/store"
import type { TabKind } from "../types"
import { closeAssistantSurfaces } from "./close"
import { SurfaceName } from "./Pill"
import type { ResolvedSurface } from "./surface"

/** The overflow pill's tab value, never the strip's controlled value. */
export const MORE_VALUE = "\u0000more"

function Row({
  tab,
  surface,
  onPick,
  onClose,
}: {
  tab: Tab
  surface: ResolvedSurface
  onPick: () => void
  onClose: () => void
}) {
  const kind = surface.desc ? (kindOf(surface.desc) as TabKind<TabDescriptor>) : null
  return (
    <Item variant="panel" className="flex-nowrap pr-1.5" data-tab-row={refKey(tab.ref)}>
      <button
        type="button"
        className="flex min-w-0 flex-1 items-center gap-2.25 text-left"
        onClick={onPick}
      >
        {kind && <kind.Icon className="size-3.5 shrink-0 opacity-60" />}
        <SurfaceName surface={surface} />
        {tab.pinned && <Pin aria-label="Pinned" className="size-3 shrink-0 fill-current" />}
        {tab.byAssistant && (
          <span
            role="img"
            aria-label="Placed by the assistant"
            className="size-1.5 shrink-0 rounded-full bg-primary"
          />
        )}
      </button>
      <IconButton label="Close tab" variant="muted" size="icon-xs" onClick={onClose}>
        <X />
      </IconButton>
    </Item>
  )
}

/** The overflow pill and the tab list it opens, which lists only the tabs the strip hides. It is a strip tab for styling, picking it only opens the list. */
export function TabListPill({
  groupId,
  tabs,
  surfaces,
  hidden,
  onClose,
}: {
  groupId: string
  tabs: Tab[]
  surfaces: ResolvedSurface[]
  hidden: number[]
  onClose: (index: number) => void
}) {
  const [open, setOpen] = useState(false)
  const hiddenKeys = hidden.flatMap((i) => (surfaces[i].desc ? [tabKey(surfaces[i].desc)] : []))
  const marked = useHighlight((s) => s.key !== null && hiddenKeys.includes(s.key))
  const assistant = tabs.filter((t) => t.byAssistant && !t.pinned).length
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <TabsTrigger
            value={MORE_VALUE}
            data-chip=""
            data-more=""
            data-highlighted={marked || undefined}
            className="shrink-0 gap-0.5"
          />
        }
      >
        {hidden.length} more
        <ChevronDown className="size-3" />
      </PopoverTrigger>
      <PopoverContent variant="panel" align="start" sideOffset={8} className="w-59">
        <div className="flex flex-col p-1">
          {hidden.map((i) => (
            <Row
              key={refKey(tabs[i].ref)}
              tab={tabs[i]}
              surface={surfaces[i]}
              onPick={() => {
                useLayoutStore.getState().activate(tabs[i].ref)
                setOpen(false)
              }}
              onClose={() => onClose(i)}
            />
          ))}
          {assistant > 0 && <Separator className="my-1" />}
          {assistant > 0 && (
            <Item
              variant="panel"
              render={<button type="button" />}
              className="text-left text-muted-foreground"
              onClick={() => {
                closeAssistantSurfaces(
                  groupId,
                  tabs.flatMap((t, i) => (t.byAssistant && !t.pinned ? [surfaces[i]] : [])),
                )
                setOpen(false)
              }}
            >
              Close the {assistant} the assistant placed
            </Item>
          )}
        </div>
      </PopoverContent>
    </Popover>
  )
}
