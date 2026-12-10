import { camera, text } from "@/workspace/field-codecs"
import { isString, isStringList, shape } from "@/workspace/scratch"
import type { FieldDef } from "@/workspace"

/**
 * The Map tab's URL state: the camera, so a link carries the view, and the clock (`t`), which
 * overrides the map's saved clock while it is set.
 */
export const MAP_TAB_FIELDS = [
  { name: "cam", default: null, history: "replace", codec: camera },
  { name: "t", default: "", history: "replace", codec: text },
] as const satisfies readonly FieldDef[]

/** The map's one selection, store-only: the layer that owns it and its picked keys. */
export const MAP_TAB_SCRATCH = shape(
  { active: "" as string, keys: [] as string[] },
  { active: isString, keys: isStringList },
)
