/** The network tab's URL fields and the network layer's params, mapped both ways so existing links keep working. */
import type { NetworkParams } from "@/features/map"

/** The values of the map section's encoding fields, as the tab holds them. */
export interface PreviewFields {
  carrier: string
  size: string
  buscolor: string
  width: string
  branchcolor: string
  buscmap: string
  branchcmap: string
  flow: boolean
  pie: boolean
  split: boolean
  /** Text, so a link's `scale=1.5` survives untouched. */
  scale: string
  hidden: string[]
  hiddencarriers: string[]
  geometry: boolean
}

export function paramsFromFields(fields: PreviewFields): NetworkParams {
  const scale = Number(fields.scale)
  return {
    carrier: fields.carrier,
    size: fields.size,
    busColor: fields.buscolor,
    width: fields.width,
    branchColor: fields.branchcolor,
    busCmap: fields.buscmap,
    branchCmap: fields.branchcmap,
    flow: fields.flow,
    pie: fields.pie,
    split: fields.split,
    scale: scale > 0 ? scale : 1,
    hiddenLayers: fields.hidden,
    hiddenCarriers: fields.hiddencarriers,
    geometry: fields.geometry,
  }
}

export function fieldsFromParams(p: NetworkParams): PreviewFields {
  return {
    carrier: p.carrier,
    size: p.size,
    buscolor: p.busColor,
    width: p.width,
    branchcolor: p.branchColor,
    buscmap: p.busCmap,
    branchcmap: p.branchCmap,
    flow: p.flow,
    pie: p.pie,
    split: p.split,
    scale: String(p.scale),
    hidden: p.hiddenLayers,
    hiddencarriers: p.hiddenCarriers,
    geometry: p.geometry,
  }
}
