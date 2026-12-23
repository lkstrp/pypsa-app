import { itemId } from "@/workspace/field-codecs"
import type { FieldDef } from "@/workspace"

/** The inputs tab's one field: the board item in focus. */
export const INPUTS_FIELDS = [
  { name: "item", default: "", history: "replace", codec: itemId },
] as const satisfies readonly FieldDef[]
