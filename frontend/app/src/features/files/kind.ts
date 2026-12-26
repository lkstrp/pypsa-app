import { lazy } from "react"
import { File } from "lucide-react"
import { baseName } from "@/lib/file-kind"
import { decodeUrlPath, encodeUrlPath } from "@/lib/url-path"
import type { TabKind } from "@/workspace"
import { FILE_FIELDS } from "./fields"

/** One current file of a project, identified by its project path. */
export type FileDescriptor = { kind: "file"; path: string; projectId: string }

export const FILE_KIND = {
  id: "file",
  segment: "files",
  isDescriptor: (v): v is FileDescriptor =>
    !!v &&
    typeof v === "object" &&
    (v as { kind?: unknown }).kind === "file" &&
    typeof (v as { path?: unknown }).path === "string" &&
    typeof (v as { projectId?: unknown }).projectId === "string",
  // Paths repeat across projects.
  key: (desc) => `${desc.projectId}/${desc.path}`,
  encodeId: (desc) => encodeUrlPath(desc.path),
  decodeId: (raw, projectId) => {
    const path = decodeUrlPath(raw)
    return path ? { kind: "file", path, projectId } : null
  },
  fields: FILE_FIELDS,
  sections: [
    {
      id: "figure",
      label: "Figure",
      unseenLabel: "New figure",
      fields: [],
      component: lazy(() => import("./sections").then((m) => ({ default: m.FigureSection }))),
    },
  ],
  defaultSection: () => "figure",
  content: lazy(() => import("./FileTab")),
  inspector: [],
  Watch: lazy(() => import("@/features/boards/watch")),
  Icon: File,
  useName: (desc) => baseName(desc.path),
  useOwner: (desc) => ({ projectId: desc.projectId }),
  references: false,
} as const satisfies TabKind<FileDescriptor, FileDescriptor>
