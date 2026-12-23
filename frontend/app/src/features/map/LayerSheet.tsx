/** The properties sheet of the selected layer. */
import { X } from "lucide-react"
import { Legend } from "@/components/map"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Slider } from "@/components/ui/slider"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useState } from "react"
import { cn } from "@/lib/utils"
import { useMapDoc } from "./doc"
import type { LayerState } from "./layers/contract"
import { Field, Section } from "./layers/controls/parts"
import { legendFromLayer } from "./layers/presentation"
import { LAYER_TYPES } from "./layers/registry"
import type { LayerRowModel } from "./model"
import { patchLayer } from "./spec"
import { useSourceActions } from "./source-actions"

export function LayerSheet({
  projectId,
  mapId,
  row,
  state,
  onClose,
}: {
  projectId: string
  mapId: string
  row: LayerRowModel
  state: LayerState<unknown>
  onClose(): void
}) {
  const { editable, update } = useMapDoc(projectId, mapId)
  const sourceActions = useSourceActions(projectId, mapId)
  const type = LAYER_TYPES.get(row.type)
  const { source } = row.instance
  const Controls = type.Controls
  const { onMarkSeen, onRepair } = sourceActions(row, state)
  // The last ready payload of this layer and type, so a pending or failed render keeps the
  // controls that can repair the params.
  const [last, setLast] = useState<{ key: string; data: unknown } | null>(null)
  const key = `${row.id}:${row.type}`
  if (state.kind === "ready" && (last?.key !== key || last.data !== state.data))
    setLast({ key, data: state.data })
  const data = state.kind === "ready" ? state.data : last?.key === key ? last.data : null

  const typeIds = LAYER_TYPES.typesFor(source)
  if (!typeIds.includes(row.type)) typeIds.unshift(row.type)
  const typeItems = typeIds.map((id) => ({
    value: id,
    label: LAYER_TYPES.get(id).label,
  }))

  return (
    <aside aria-label="Layer properties" className="flex h-full min-h-0 flex-col">
      <header className="flex h-9 shrink-0 items-center justify-between gap-2 border-b pr-1.5 pl-3">
        <span className="truncate text-panel font-medium">{row.name}</span>
        <IconButton label="Close properties" size="icon-xs" onClick={onClose}>
          <X className="size-3.5" />
        </IconButton>
      </header>
      <Tabs defaultValue="style" className="min-h-0 flex-1 gap-0">
        <TabsList variant="line" className="mx-3 mt-2">
          <TabsTrigger value="style">Style</TabsTrigger>
          <TabsTrigger value="data">Data</TabsTrigger>
        </TabsList>
        <TabsContent value="style" className="min-h-0 overflow-y-auto p-3">
          <div className="flex flex-col gap-4">
            {row.legend && (
              <Section title="Legend">
                <div className="flex flex-col gap-1.5">
                  <Legend {...legendFromLayer(row.legend)} />
                </div>
              </Section>
            )}
            {Controls && (
              <Controls
                params={row.instance.params}
                data={data}
                disabled={!editable}
                onParams={(params) => update((s) => patchLayer(s, row.id, { params } as never))}
              />
            )}
            <Section title="Display">
              <Field label="Opacity" group>
                <div className="flex items-center gap-2">
                  <Slider
                    aria-label="Opacity"
                    min={0}
                    max={100}
                    step={5}
                    disabled={!editable}
                    value={Math.round(row.opacity * 100)}
                    onValueChange={(v) =>
                      update((s) =>
                        patchLayer(s, row.id, {
                          opacity: (v as number) / 100,
                        }),
                      )
                    }
                  />
                  <span className="w-9 shrink-0 text-right tabular-nums text-muted-foreground">
                    {Math.round(row.opacity * 100)}%
                  </span>
                </div>
              </Field>
            </Section>
          </div>
        </TabsContent>
        <TabsContent value="data" className="min-h-0 overflow-y-auto p-3">
          <div className="flex flex-col gap-4">
            <Section title="Source">
              <p className="font-mono text-xs break-all">{source.path}</p>
              {row.status === "changed" && (
                <p className="text-xs text-muted-foreground">
                  Source changed since this map was saved
                </p>
              )}
              {row.status === "missing" && (
                <p className="text-xs text-muted-foreground">Source missing</p>
              )}
              {row.stateText && row.status === "ok" && (
                <p
                  title={row.stateText}
                  className={cn(
                    "line-clamp-3 text-xs break-words",
                    row.stateError ? "text-destructive" : "text-muted-foreground",
                  )}
                >
                  {row.stateText}
                </p>
              )}
              {editable && onMarkSeen && (
                <Button type="button" size="sm" variant="outline" onClick={onMarkSeen}>
                  Mark as seen
                </Button>
              )}
              {editable && onRepair && (
                <Button type="button" size="sm" variant="outline" onClick={onRepair}>
                  Repair…
                </Button>
              )}
            </Section>
            <Section title="Layer type">
              <Select
                value={row.type}
                items={typeItems}
                disabled={!editable}
                onValueChange={(next) => {
                  if (!next || next === row.type) return
                  update((s) =>
                    patchLayer(s, row.id, {
                      type: next,
                      params: LAYER_TYPES.defaults(next),
                    } as never),
                  )
                }}
              >
                <SelectTrigger aria-label="Layer type" size="sm" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {typeItems.map((t) => (
                    <SelectItem key={t.value} value={t.value}>
                      {t.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Section>
          </div>
        </TabsContent>
      </Tabs>
    </aside>
  )
}
