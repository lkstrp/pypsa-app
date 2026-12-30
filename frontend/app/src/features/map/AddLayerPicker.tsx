/** The add-layer popover, a searchable list of the project's sources. */
import { useState, type RefObject } from "react"
import { hashKey, useQueryClient, type Query } from "@tanstack/react-query"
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
import { fileState, useMapSources } from "@/lib/api/queries"
import { useScratch } from "@/workspace"
import { holdDraft, useMapDoc, useMapDocStore } from "./doc"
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
  const { spec, update } = useMapDoc(projectId, mapId)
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
      items: g.entries.filter(
        (e) =>
          e.name.toLowerCase().includes(needle) || e.source.path.toLowerCase().includes(needle),
      ),
    }))
    .filter((g) => g.items.length > 0)

  // Swaps a new layer's defaults for params its source draws, unless the user edited them first.
  // The draft is held while the probes run, so closing the tab does not drop the layer or the seed.
  const seedParams = async (
    id: string,
    type: string,
    source: PickerEntry["source"],
    defaults: unknown,
  ): Promise<void> => {
    const layerType = LAYER_TYPES.get(type)
    if (!layerType.initialParams) return
    const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
    const stillDefaults = () => {
      const layer = useMapDocStore.getState().drafts[mapId]?.spec.layers?.find((l) => l.id === id)
      return !!layer && layer.type === type && same(layer.params, defaults)
    }
    const release = holdDraft(mapId, queryClient)
    try {
      // A file a run holds live cannot say what it draws yet.
      let blocked = false
      let drew = false
      const params = await layerType.initialParams((p) =>
        queryClient
          .fetchQuery({
            ...layerType.load(source, p, { projectId, version: undefined }),
            retry: false,
          })
          .then(
            () => (drew = true),
            (error) => {
              if (fileState(error)) blocked = true
              return false
            },
          ),
      )
      if (!same(params, defaults)) {
        update((s) => {
          const layer = s.layers?.find((l) => l.id === id)
          return layer && layer.type === type && same(layer.params, defaults)
            ? patchLayer(s, id, { params } as never)
            : s
        })
      } else if (blocked && !drew) {
        // The layer's own render polls the file, so probe again once it settles.
        const hash = hashKey(
          layerType.load(source, defaults, { projectId, version: undefined }).queryKey,
        )
        const cache = queryClient.getQueryCache()
        let done = false
        const settle = (query: Query) => {
          const { fetchStatus, status, error } = query.state
          if (done || fetchStatus !== "idle" || (status === "error" && fileState(error))) return
          done = true
          unsubscribe()
          if (stillDefaults()) void seedParams(id, type, source, defaults)
        }
        const unsubscribe = cache.subscribe((event) => {
          if (event.query.queryHash !== hash) return
          if (event.type === "removed") {
            done = true
            unsubscribe()
            return
          }
          settle(event.query)
        })
        // The query may have settled while a later probe was still pending.
        const now = cache.get(hash)
        if (now) settle(now)
      }
    } finally {
      release()
    }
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
      <PopoverContent variant="panel" anchor={anchor} align="start" className="w-64">
        <Command items={groups} value={query} onValueChange={setQuery}>
          <CommandInput placeholder="Search sources…" />
          <CommandList>
            <CommandEmpty>{sources ? "No sources found." : "Loading…"}</CommandEmpty>
            {groups.map((group) => (
              <CommandGroup key={group.value} heading={group.value} items={group.items}>
                {group.items.map((entry) => {
                  // A network entry shows the explorer's network icon, whatever layer type it opens as.
                  const typeIcon = Object.hasOwn(TYPE_ICONS, entry.type)
                    ? TYPE_ICONS[entry.type]!
                    : Shapes
                  const Icon = entry.source.kind === "network" ? PypsaIcon : typeIcon
                  return (
                    <CommandItem
                      key={`${entry.source.kind}:${entry.source.path}`}
                      value={entry}
                      onClick={() => pick(entry)}
                      className="h-auto min-h-8 py-1"
                    >
                      <Icon className="size-4 shrink-0" />
                      <span className="flex min-w-0 flex-col">
                        <span className="truncate">{entry.name}</span>
                        {entry.source.path !== entry.name && (
                          <span className="truncate font-mono text-xs text-muted-foreground">
                            {entry.source.path}
                          </span>
                        )}
                      </span>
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
