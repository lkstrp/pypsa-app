/** The layer contract the queries layer shares with the map feature. */

export type LayerSource =
  | { kind: "file"; path: string; hash?: string }
  | { kind: "network"; path: string; hash?: string }

export interface LayerInstance<P = unknown> {
  id: string
  type: string
  source: LayerSource
  params: P
  visible: boolean
  opacity?: number
  name?: string
}
