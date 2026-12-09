/** The network layer's params: the encoding and visibility state the standalone map kept in URL fields. */
import { z } from "zod"

export const networkParams = z.strictObject({
  /** The bus carrier the map is drawn for; empty is the network's default. */
  carrier: z.string().default(""),
  size: z.string().default(""),
  busColor: z.string().default(""),
  width: z.string().default(""),
  branchColor: z.string().default(""),
  busCmap: z.string().default(""),
  branchCmap: z.string().default(""),
  flow: z.boolean().default(true),
  pie: z.boolean().default(true),
  split: z.boolean().default(false),
  scale: z.number().default(1),
  hiddenLayers: z.array(z.string()).default(() => []),
  hiddenCarriers: z.array(z.string()).default(() => []),
  geometry: z.boolean().default(false),
})
export type NetworkParams = z.output<typeof networkParams>
