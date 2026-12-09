import { camera } from "@/workspace/field-codecs"
import type { FieldDef } from "@/workspace"

/** The Map tab's URL state: the camera, so a link carries the view. */
export const MAP_TAB_FIELDS = [
  { name: "cam", default: null, history: "replace", codec: camera },
] as const satisfies readonly FieldDef[]
