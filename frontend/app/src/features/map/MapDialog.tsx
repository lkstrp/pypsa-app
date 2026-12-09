/** A map layer on the map: the figure's grid, geometry or capacity map over the shared basemap, in the pill's fullscreen frame. */
import { useMemo, useRef, useState } from "react"
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { useIsDark } from "@/lib/theme"
import type { MapPayload } from "@/features/charts"
import { LayerPanel } from "./LayerPanel"
import { MapStage } from "./MapStage"
import { instanceOfDefinition } from "./layers/chart-query"
import type { LayerInstance, LayerState } from "./layers/contract"
import { LAYER_TYPES } from "./layers/registry"
import type { LayerRow } from "./model"
import type { ClockValue } from "./clock/clock"
import type { MapSelection } from "./selection/selection"
import { useLayerMap } from "./use-layer-map"

const noop = () => {}
const NO_SELECTION: MapSelection = { active: null, keys: [] }
const NO_CLOCK: ClockValue = { step: "all", at: null }

function MapBody({ payload, title }: { payload: MapPayload; title: string }) {
  const isDark = useIsDark()
  const [opacity, setOpacity] = useState<number | undefined>(undefined)
  const [panel, setPanel] = useState(true)
  const instances = useMemo<LayerInstance[]>(
    () => [
      {
        ...instanceOfDefinition("dialog", payload.definition),
        visible: true,
        opacity,
      },
    ],
    [payload, opacity],
  )
  const preloaded = useMemo(
    (): Record<string, LayerState<unknown>> => ({
      dialog: { kind: "ready", data: payload },
    }),
    [payload],
  )
  const titles = useMemo(() => ({ dialog: title }), [title])
  const map = useLayerMap({
    registry: LAYER_TYPES,
    instances,
    ctx: { projectId: "", version: undefined },
    clock: { value: NO_CLOCK, onValue: noop },
    selection: { value: NO_SELECTION, onValue: noop },
    isDark,
    titles,
    preloaded,
  })
  const { layers } = map
  const rows = useMemo<LayerRow[]>(
    () =>
      layers.map((l) => ({
        entryId: l.instance.id,
        title,
        file: l.instance.source.path,
        origin: payload.credit ?? "",
        hidden: false,
        opacity: l.opacity,
        legend: l.built?.legend ?? null,
        stateText: null,
        layer: l.built,
        instance: l.instance,
      })),
    [layers, title, payload.credit],
  )

  return (
    <MapStage
      map={map}
      rows={rows}
      viewport={null}
      onViewport={noop}
      panel={panel}
      onPanel={setPanel}
      renderPanel={(close) => (
        <LayerPanel mode="static" rows={rows} onOpacity={(_, v) => setOpacity(v)} onClose={close} />
      )}
    />
  )
}

export default function MapDialog({
  open,
  onOpenChange,
  payload,
  title,
}: {
  open: boolean
  onOpenChange(open: boolean): void
  payload: MapPayload
  title: string
}) {
  // The popup takes initial focus, since a button would open its tooltip and eat the first Escape.
  const popup = useRef<HTMLDivElement>(null)
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent ref={popup} size="full" className="h-viewport-85" initialFocus={popup}>
        <DialogHeader>
          <DialogTitle className="pr-8">{title}</DialogTitle>
        </DialogHeader>
        <div className="relative min-h-0 flex-1 overflow-hidden rounded-md">
          {open && <MapBody payload={payload} title={title} />}
        </div>
      </DialogContent>
    </Dialog>
  )
}
