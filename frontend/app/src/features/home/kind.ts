import { lazy } from "react"
import { House } from "lucide-react"
import type { TabKind } from "@/workspace"

/** The project's home as a surface: one per project, no id. */
export type HomeDescriptor = { kind: "home"; projectId: string }

const content = lazy(() => import("./HomeTab"))

export const HOME_KIND = {
  id: "home",
  segment: "home",
  isDescriptor: (v): v is HomeDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "home" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  key: (desc) => desc.projectId,
  encodeId: () => "",
  decodeId: (raw, projectId) => (raw === "" ? { kind: "home", projectId } : null),
  fields: [],
  sections: [{ id: "home", label: "Home", fields: [], component: content }],
  defaultSection: () => "home",
  content,
  inspector: [],
  Icon: House,
  useName: () => "Home",
  useOwner: (desc) => ({ projectId: desc.projectId }),
  references: false,
} as const satisfies TabKind<HomeDescriptor, HomeDescriptor>
