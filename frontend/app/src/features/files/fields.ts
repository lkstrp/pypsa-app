import { itemId, text } from "@/workspace/field-codecs"
import type { FieldDef } from "@/workspace"

/** The file tab's fields, the figure in focus, and the run it was opened from. */
export const FILE_FIELDS = [
  { name: "item", default: "", codec: itemId },
  { name: "run", default: "", codec: text },
] as const satisfies readonly FieldDef[]
