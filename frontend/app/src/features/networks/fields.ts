import { itemId, oneOf, text } from "@/workspace/field-codecs"
import type { FieldDef } from "@/workspace"

/** The network tab's own fields: which section, the focused item, and the table component and row it shows. */
export const NETWORK_FIELDS = [
  { name: "component", default: "", history: "replace", codec: text },
  { name: "row", default: "", history: "replace", codec: text },
  { name: "item", default: "", history: "replace", codec: itemId },
  {
    name: "section",
    default: "results",
    history: "replace",
    codec: oneOf(["results", "map", "tables"]),
  },
] as const satisfies readonly FieldDef[]
