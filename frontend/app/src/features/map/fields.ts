import { camera, flag, list, text, weights } from "@/workspace/field-codecs"
import { isString, isStringList, shape } from "@/workspace/scratch"
import type { FieldDef } from "@/workspace"

/** The Map tab's URL state: camera, hidden entry ids, per-layer opacity, the panel and the clock. */
export const MAP_TAB_FIELDS = [
  { name: "cam", default: null, history: "replace", codec: camera },
  { name: "off", default: [] as string[], history: "push", codec: list() },
  { name: "alpha", default: {} as Record<string, number>, history: "replace", codec: weights },
  { name: "panel", default: true, history: "push", codec: flag },
  { name: "t", default: "", history: "replace", codec: text },
] as const satisfies readonly FieldDef[]

/** The map's one selection, store-only: the layer that owns it and its picked keys. */
export const MAP_TAB_SCRATCH = shape(
  { active: "" as string, keys: [] as string[] },
  { active: isString, keys: isStringList },
)
