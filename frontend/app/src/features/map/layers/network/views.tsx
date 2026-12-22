/** The network type's Legend, Hover and Inspector, over what its `build` left in `built.detail`. */
import { Legend } from "@/components/map"
import { Surface } from "@/components/ui/surface"
import { useIsDark } from "@/lib/theme"
import type { HoverProps, InspectorProps, LayerView } from "../contract"
import { BUS_PREFIX, selectionOf, type NetworkLayerDetail } from "./derive"
import { BusCard, EdgeCard } from "./hover"
import { MapInspector } from "./inspector"
import { legendFromNetwork } from "./legend"
import type { NetworkParams } from "./params"
import { inspectorTargetOf, parseBranch } from "./selection"
import type { NetworkData } from "./type"
import type { SourceValuesResponse } from "@/lib/api/types"

type View = LayerView<NetworkParams, NetworkData, SourceValuesResponse>

const detailOf = (view: { built: { detail?: unknown } }) => view.built.detail as NetworkLayerDetail

/** The clock names a snapshot this layer has no data for; the layer shows its nearest. */
const noteOf = (view: View) =>
  view.time && !view.time.exact ? `showing ${view.time.label}` : undefined

export function NetworkLegend(view: View) {
  const { params, onParams } = view
  const { legend } = detailOf(view)
  const toggle = (carrier: string) => {
    const hidden = new Set(params.hiddenCarriers)
    if (!hidden.delete(carrier)) hidden.add(carrier)
    onParams({ ...params, hiddenCarriers: [...hidden] })
  }
  if (!legend.hasContent) return null
  return (
    <Surface
      variant="float"
      className="absolute top-2 left-2 flex max-h-50p w-48 flex-col gap-1.5 p-2.5"
    >
      <Legend {...legendFromNetwork(legend, toggle, noteOf(view))} />
    </Surface>
  )
}

export function NetworkHover(props: HoverProps<NetworkParams, NetworkData, SourceValuesResponse>) {
  const { hover, data } = props
  const isDark = useIsDark()
  const { glyphs, legend, tables } = detailOf(props)
  if (hover.kind === "bus") {
    return (
      <BusCard
        index={hover.index}
        geo={data.geo}
        busTable={tables.busTable}
        unit={legend.busUnit}
        colorFor={(c) => data.carriers.colorFor(c, isDark)}
        nameFor={data.carriers.nameFor}
      />
    )
  }
  if (hover.kind === "edge") {
    return (
      <EdgeCard
        index={hover.index}
        geo={data.geo}
        branchVals={glyphs.branchValues}
        branchUnit={legend.branchUnit}
        flowVals={glyphs.flowValues}
        flowUnit={legend.flowUnit}
      />
    )
  }
  return null
}

export function NetworkInspector(
  props: InspectorProps<NetworkParams, NetworkData, SourceValuesResponse>,
) {
  const { data, selection, title, onSelection, onShowInTables } = props
  const isDark = useIsDark()
  const { encoding, glyphs, legend, tables } = detailOf(props)
  const { buses, branch } = selectionOf(selection)
  const target = inspectorTargetOf(
    buses,
    branch === null ? null : parseBranch(branch),
    glyphs,
    data.geo,
  )
  if (!target) return null
  return (
    <MapInspector
      target={target}
      geo={data.geo}
      busTable={tables.busTable}
      branchVals={glyphs.branchValues}
      branchLabel={legend.branchLabel}
      branchUnit={legend.branchUnit}
      branchColorVals={glyphs.branchColorValues}
      branchColorLabel={legend.branchColorLabel}
      branchColorUnit={legend.branchColorUnit}
      flowVals={glyphs.flowValues}
      split={encoding.splitActive}
      busUnit={legend.busUnit}
      flowUnit={legend.flowUnit}
      colorFor={(c) => data.carriers.colorFor(c, isDark)}
      nameFor={data.carriers.nameFor}
      onSelect={(location) => onSelection([BUS_PREFIX + location])}
      onClose={() => onSelection([])}
      onShowInTables={onShowInTables}
      layer={title}
      note={noteOf(props)}
    />
  )
}
