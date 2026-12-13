/** What the encoding editor and its toolbar chips read and write: a layer's params and the catalog. */
import { encodingOf, type NetworkEncoding } from "./encoding"
import { formatSourceRef, NONE, type PickerChannel, type SourceRef } from "./model"
import type { NetworkParams } from "./params"
import type { NetworkData } from "./type"

/** What the editor reads of a layer's data: the carriers, and the source catalog once it has arrived. */
export type ControlsData = Pick<NetworkData, "geo"> & Partial<Pick<NetworkData, "sources">>

export interface ControlsProps {
  params: NetworkParams
  onParams(next: NetworkParams): void
  data?: ControlsData | null
  /** Set for a viewer: the controls show the params but write nothing. */
  disabled?: boolean
}

/** The params' fields each picker channel writes. */
const CHANNEL_FIELD = {
  size: "size",
  buscolor: "busColor",
  width: "width",
  branchcolor: "branchColor",
} as const satisfies Record<PickerChannel, keyof NetworkParams>

/** The encoding resolved against the catalog, and a patch writer over params. */
export function useEditing({ params, onParams, data }: ControlsProps) {
  const sources = data?.sources
  const encoding: NetworkEncoding = encodingOf(params, sources)
  const patch = (next: Partial<NetworkParams>) => onParams({ ...params, ...next })
  const onChannel = (channel: PickerChannel, ref: SourceRef | null) =>
    patch({ [CHANNEL_FIELD[channel]]: ref ? formatSourceRef(ref) : NONE })
  return { sources, encoding, patch, onChannel }
}
