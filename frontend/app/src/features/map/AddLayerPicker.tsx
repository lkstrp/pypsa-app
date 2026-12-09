/** The add-layer popover, a searchable list of the project's sources. */
import { useState, type RefObject } from "react"
import { useQueryClient } from "@tanstack/react-query"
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
import { newLayerId, repairSource, addLayer, patchLayer } from "./spec"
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
  const queryClient = useQueryClient()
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

  // Swaps a new layer's defaults for params its source draws, unless the user edited them first.
  // A successful try warms the cache the layer's own render then reads.
  const seedParams = async (
    id: string,
    type: string,
    source: PickerEntry["source"],
    defaults: unknown,
  ) => {
    const layerType = LAYER_TYPES.get(type)
    if (!layerType.initialParams) return
    const params = await layerType.initialParams((p) =>
      queryClient
        .fetchQuery({
          ...layerType.load(source, p, { projectId, version: undefined }),
          retry: false,
        })
        .then(
          () => true,
          () => false,
        ),
    )
    const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
    if (same(params, defaults)) return
    update((s) => {
      const layer = s.layers?.find((l) => l.id === id)
      return layer && layer.type === type && same(layer.params, defaults)
        ? patchLayer(s, id, { params } as never)
        : s
    })
  }

  const close = () => {
    closePicker()
    setQuery("")
  }

  const pick = ({ source, type }: PickerEntry) => {
    if (picker?.mode === "repair") {
      update((s) => repairSource(s, picker.layerId, source))
    } else {
      const id = newLayerId()
      const defaults = LAYER_TYPES.defaults(type)
      update((s) =>
        addLayer(s, {
          id,
          type,
          source,
          params: defaults,
          visible: true,
        } as never),
      )
      setSelection({ active: id, keys: [] })
      setSheet(true)
      void seedParams(id, type, source, defaults)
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
