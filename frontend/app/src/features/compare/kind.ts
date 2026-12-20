import { lazy } from "react"
import { Columns2 } from "lucide-react"
import type { SingleDescriptor, TabKind } from "@/workspace"
import { decodeCompareId, encodeCompareId } from "./compare-id"
import { useCompareName } from "./use-compare-name"

/** Two surfaces shown side by side in one tab. A half is never a compare. */
export type CompareDescriptor = {
  kind: "compare"
  projectId: string
  a: SingleDescriptor
  b: SingleDescriptor
}

const content = lazy(() => import("./CompareView"))

export const COMPARE_KIND = {
  id: "compare",
  segment: "compare",
  isDescriptor: (v): v is CompareDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "compare" &&
    typeof (v as { projectId?: unknown }).projectId === "string" &&
    !!(v as { a?: unknown }).a &&
    !!(v as { b?: unknown }).b,
  key: (desc) => encodeCompareId(desc.a, desc.b),
  encodeId: (desc) => encodeCompareId(desc.a, desc.b),
  decodeId: (raw, projectId) => {
    const halves = decodeCompareId(raw, projectId)
    return halves ? { kind: "compare", projectId, ...halves } : null
  },
  fields: [],
  sections: [{ id: "compare", label: "Compare", fields: [], component: content }],
  defaultSection: () => "compare",
  content,
  inspector: [],
  Icon: Columns2,
  useName: useCompareName,
  useOwner: (desc) => ({ projectId: desc.projectId }),
  references: false,
} as const satisfies TabKind<CompareDescriptor, CompareDescriptor>
