/** The add-layer popover, a searchable list of the project's sources. */
import { useState, type RefObject } from "react"
import { Grid3x3, PieChart, Shapes, type LucideIcon } from "lucide-react"
import { PypsaIcon } from "@/components/PypsaIcon"
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import { Popover, PopoverContent } from "@/components/ui/popover"
import { useMapSources } from "@/lib/api/queries"
import { useScratch } from "@/workspace"
import { useMapDoc } from "./doc"
import { LAYER_TYPES } from "./layers/registry"
import { newLayerId, repairSource, addLayer } from "./spec"
import { pickerGroups, type PickerEntry } from "./sources"
import { useMapUi } from "./ui"

const TYPE_ICONS: Record<string, LucideIcon> = {
  grid: Grid3x3,
  geometry: Shapes,
  capacity_map: PieChart,
}

export function AddLayerPicker({
  projectId,
  mapId,
  anchor,
}: {
  projectId: string
  mapId: string
  anchor: RefObject<HTMLElement | null>
}) {
  const { spec, update } = useMapDoc(mapId)
  const { picker, closePicker, setSheet } = useMapUi(mapId)
  const [, setSelection] = useScratch("layers")
  const { data: sources } = useMapSources(picker ? projectId : undefined)
  const [query, setQuery] = useState("")

  const repairing =
    picker?.mode === "repair" ? spec?.layers?.find((l) => l.id === picker.layerId) : undefined
  const accepts = repairing ? LAYER_TYPES.get(repairing.type).accepts : undefined
  const needle = query.trim().toLowerCase()
  const groups = (sources ? pickerGroups(sources, accepts) : [])
    .map((g) => ({
      value: g.label,
      items: g.entries.filter((e) => e.name.toLowerCase().includes(needle)),
    }))
    .filter((g) => g.items.length > 0)

  const close = () => {
    closePicker()
    setQuery("")
  }

  const pick = ({ source, type }: PickerEntry) => {
    if (picker?.mode === "repair") {
      update((s) => repairSource(s, picker.layerId, source))
    } else {
      const id = newLayerId()
      update((s) =>
        addLayer(s, {
          id,
          type,
          source,
          params: LAYER_TYPES.defaults(type),
          visible: true,
        } as never),
      )
      setSelection({ active: id, keys: [] })
      setSheet(true)
    }
    close()
  }

  return (
    <Popover open={!!picker} onOpenChange={(open) => !open && close()}>
      <PopoverContent anchor={anchor} align="start" className="w-64 p-0">
        <Command items={groups} value={query} onValueChange={setQuery}>
          <CommandInput placeholder="Search sources…" />
          <CommandList>
            <CommandEmpty>{sources ? "No sources found." : "Loading…"}</CommandEmpty>
            {groups.map((group) => (
              <CommandGroup key={group.value} heading={group.value} items={group.items}>
                {group.items.map((entry) => {
                  // A network entry shows the explorer's network icon, whatever layer type it opens as.
                  const Icon =
                    entry.source.kind === "network" ? PypsaIcon : (TYPE_ICONS[entry.type] ?? Shapes)
                  return (
                    <CommandItem
                      key={`${entry.source.kind}:${entry.source.path}`}
                      value={entry}
                      onClick={() => pick(entry)}
                    >
                      <Icon className="size-4 shrink-0" />
                      <span className="truncate">{entry.name}</span>
                    </CommandItem>
                  )
                })}
              </CommandGroup>
            ))}
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  )
}
