import { camera, flag, list, text } from "@/workspace/field-codecs"
import { isString, isStringList, shape } from "@/workspace/scratch"
import type { FieldDef } from "@/workspace"

/** The map section's URL-carried state. `hidden` lists branch layer keys (`component:carrier`). */
export const MAP_FIELDS = [
  { name: "carrier", default: "", codec: text },
  { name: "size", default: "", codec: text },
  { name: "buscolor", default: "", codec: text },
  { name: "width", default: "", codec: text },
  { name: "branchcolor", default: "", codec: text },
  { name: "buscmap", default: "", codec: text },
  { name: "branchcmap", default: "", codec: text },
  { name: "flow", default: true, codec: flag },
  { name: "pie", default: true, codec: flag },
  { name: "split", default: false, codec: flag },
  { name: "scale", default: "1", codec: text },
  { name: "t", default: "", codec: text },
  { name: "v", default: null, codec: camera },
  { name: "hidden", default: [] as string[], codec: list() },
  { name: "hiddencarriers", default: [] as string[], codec: list() },
  { name: "geometry", default: false, codec: flag },
] as const satisfies readonly FieldDef[]

/** The map section's store-only state: the layer that owns the picked keys, and the keys themselves. */
export const MAP_SCRATCH = shape(
  { active: "", keys: [] as string[] },
  { active: isString, keys: isStringList },
)
